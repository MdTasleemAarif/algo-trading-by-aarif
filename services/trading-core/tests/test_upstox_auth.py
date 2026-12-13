"""Official authentication renewal without real credentials or broker orders."""
import asyncio
import base64
from datetime import datetime,timedelta,timezone
import hashlib
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import AsyncMock,patch

from cryptography.fernet import Fernet
from fastapi.testclient import TestClient
import httpx

from app.adapters.upstox import UpstoxAdapter
from app.main import create_app
from app.platform.contracts import Mode,TradingError
from app.platform.engine import TradingPlatform
from app.platform.security import totp
from app.platform.store import Store
from app.platform.upstox_auth import AUTH_URL,PROFILE_URL,UpstoxAuthRenewal,managed_credential
from app.platform.vault import decrypt,encrypt
from app.platform.venues import VenueService,token_expiry

API_KEY='unit-test-upstox-app-key'
PIN='123456'
SEED='JBSWY3DPEHPK3PXP'
TOKEN='unit-test-managed-token-not-a-broker-secret'
PASSWORD='unit-test-owner-password-2026'


class AuthFixture:
    def setUp(self):
        self.tmp=TemporaryDirectory()
        self.env=patch.dict(os.environ,{'APP_ENCRYPTION_KEY':Fernet.generate_key().decode(),'UPSTOX_AUTO_TOKEN_RENEWAL_ENABLED':'false',
                                      'TRADING_MODE':'PAPER','RUNTIME_MODE_SWITCH_ENABLED':'false','ADMIN_PASSWORD':'',
                                      'UPSTOX_ANALYTICS_TOKEN':'','UPSTOX_ACCESS_TOKEN':'legacy-environment-token'})
        self.env.start()
        self.store=Store(str(Path(self.tmp.name)/'auth.db'))
        self.platform=TradingPlatform(self.store)
        self.service=UpstoxAuthRenewal(self.platform)

    def tearDown(self):
        self.env.stop();self.tmp.cleanup()

    def link(self,enabled=True):return self.service.configure(API_KEY,PIN,SEED,enabled,'owner')

    def expire(self):
        with self.store.transaction() as tx:
            row=tx.get('broker_credentials','UPSTOX');row['expires_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put('broker_credentials','UPSTOX',row)


class RenewalTests(AuthFixture,unittest.IsolatedAsyncioTestCase):
    async def mint(self):
        with patch.object(self.service,'_request',new=AsyncMock(return_value=(TOKEN,token_expiry(),'account-hash'))):
            return await self.service.run_once()

    async def test_disabled_is_inert_and_never_changes_trading_mode(self):
        with patch.object(self.service,'_request',new=AsyncMock()) as request:
            self.assertEqual((await self.service.run_once())['state'],'DISABLED');request.assert_not_awaited()
        self.assertIsNone(managed_credential(self.platform))
        self.assertEqual(self.platform.mode,Mode.PAPER)
        self.assertEqual(self.store.list('live_orders'),[])

    async def test_secrets_encrypted_and_valid_token_is_not_rotated(self):
        self.link();status=await self.mint()
        self.assertEqual(status['state'],'AUTH_VALID')
        stored=json.dumps(self.store.list('broker_auth_settings')+self.store.list('broker_credentials')+self.store.list('audit'))
        for secret in (API_KEY,PIN,SEED,TOKEN):self.assertNotIn(secret,stored);self.assertNotIn(secret,json.dumps(status))
        self.assertEqual(managed_credential(self.platform)['token'],TOKEN)
        with patch.object(self.service,'_request',new=AsyncMock()) as request:
            await self.service.run_once();request.assert_not_awaited()
        self.assertEqual(self.store.read('broker_auth_status','UPSTOX')['attempts'],1)
        self.assertEqual(self.platform.mode,Mode.PAPER)
        self.assertEqual(self.store.list('live_orders'),[])

    async def test_expired_managed_token_never_falls_back_and_next_day_renews(self):
        self.link();await self.mint();self.expire()
        self.assertEqual(VenueService(self.platform).upstox_trading_credential()['token'],'')
        with self.store.transaction() as tx:
            row=tx.get('broker_auth_status','UPSTOX');row['attempt_day']='2000-01-01';tx.put('broker_auth_status','UPSTOX',row)
        self.assertEqual((await self.mint())['state'],'AUTH_VALID')
        self.assertEqual(self.store.read('broker_auth_status','UPSTOX')['attempts'],1)

    async def test_official_request_uses_totp_and_verifies_profile(self):
        self.link();job=self.service._begin();calls=[]
        def handle(request):
            calls.append(request)
            if str(request.url)==AUTH_URL:
                self.assertEqual(request.method,'POST');self.assertEqual(request.headers['x-api-key'],API_KEY)
                body=json.loads(request.content);self.assertEqual(body['pin'],PIN)
                counter=int(datetime.now(timezone.utc).timestamp())//30
                self.assertIn(body['totp'],[totp(SEED,counter),totp(SEED,counter-1)])
                return httpx.Response(200,json={'access_token':TOKEN})
            self.assertEqual(str(request.url),PROFILE_URL);self.assertEqual(request.headers['authorization'],'Bearer '+TOKEN)
            return httpx.Response(200,json={'data':{'user_id':'unit-account','is_active':True}})
        client=httpx.AsyncClient
        with patch('app.platform.upstox_auth.httpx.AsyncClient',side_effect=lambda **kwargs:client(transport=httpx.MockTransport(handle),**kwargs)):
            token,expiry,account=await self.service._request(job)
        self.assertEqual(len(calls),2);self.assertEqual(token,TOKEN);self.assertEqual(expiry,token_expiry())
        self.assertEqual(account,hashlib.sha256(b'unit-account').hexdigest())
        self.service._save(job,token,expiry,account);self.service.lease.release()

    async def test_analytics_jwt_invalid_clock_and_changed_account_are_rejected(self):
        self.link();job=self.service._begin();client=httpx.AsyncClient
        long_token='e30.'+base64.urlsafe_b64encode(json.dumps({'exp':(datetime.now(timezone.utc)+timedelta(days=365)).timestamp()}).encode()).decode().rstrip('=')+'.signature'
        for error,token,date,expected_account in (
            ('UPSTOX_AUTH_INVALID_EXPIRY',long_token,None,None),
            ('UPSTOX_AUTH_CLOCK_SKEW',TOKEN,'Mon, 01 Jan 2001 00:00:00 GMT',None),
            ('UPSTOX_AUTH_ACCOUNT_CHANGED',TOKEN,None,'other-account-hash')):
            def handle(request):
                if str(request.url)==AUTH_URL:return httpx.Response(200,json={'access_token':token},headers={'Date':date} if date else {})
                return httpx.Response(200,json={'data':{'user_id':'unit-account'}})
            with patch('app.platform.upstox_auth.httpx.AsyncClient',side_effect=lambda **kwargs:client(transport=httpx.MockTransport(handle),**kwargs)):
                with self.assertRaisesRegex(TradingError,error):await self.service._request({**job,'account_hash':expected_account})
        self.assertEqual(self.store.list('broker_credentials'),[]);self.service.lease.release()

    async def test_rejected_pin_stops_until_owner_relinks(self):
        self.link()
        with patch.object(self.service,'_request',new=AsyncMock(side_effect=TradingError('UPSTOX_AUTOMATIC_LOGIN_REJECTED'))) as request:
            state=await self.service.run_once();await self.service.run_once()
            self.assertEqual(request.await_count,1);self.assertTrue(state['blocked']);self.assertEqual(state['state'],'OWNER_REVIEW_REQUIRED')
        self.link();self.assertEqual((await self.mint())['state'],'AUTH_VALID')

    async def test_documented_login_errors_require_correct_owner_action(self):
        self.link();client=httpx.AsyncClient
        for code,reason,blocked in (('UDAPI100098','UPSTOX_TOTP_NOT_ENABLED',True),('UDAPI100101','UPSTOX_INDIVIDUAL_APP_REQUIRED',True),('UDAPI100099','UPSTOX_AUTH_SERVICE_RATE_LIMITED',False)):
            self.link()
            def handle(request):return httpx.Response(400,json={'errors':[{'errorCode':code,'message':'untrusted private provider details'}]})
            with patch('app.platform.upstox_auth.httpx.AsyncClient',side_effect=lambda **kwargs:client(transport=httpx.MockTransport(handle),**kwargs)):
                state=await self.service.run_once()
            self.assertEqual(state['reason'],reason);self.assertEqual(state['blocked'],blocked)
            self.assertNotIn('untrusted private provider details',json.dumps(self.store.list('audit')))

    async def test_retry_is_persisted_bounded_and_shared_across_restarts(self):
        self.link()
        async def fail(job):
            self.assertEqual(self.store.read('broker_auth_status','UPSTOX')['state'],'REQUESTING_TOKEN')
            raise httpx.ConnectError('secret broker body must not appear in audit')
        for attempt in range(3):
            with patch.object(self.service,'_request',side_effect=fail):await self.service.run_once()
            replacement=UpstoxAuthRenewal(self.platform)
            with patch.object(replacement,'_request',new=AsyncMock()) as request:
                await replacement.run_once();request.assert_not_awaited()
            with self.store.transaction() as tx:
                state=tx.get('broker_auth_status','UPSTOX');state['retry_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put('broker_auth_status','UPSTOX',state)
        with patch.object(self.service,'_request',new=AsyncMock()) as request:
            state=await self.service.run_once();request.assert_not_awaited();self.assertEqual(state['state'],'DAILY_RETRY_LIMIT_REACHED')
        self.assertNotIn('secret broker body',json.dumps(self.store.list('audit')))

    async def test_replicas_and_relink_fence_old_result(self):
        self.link();job=self.service._begin()
        second=UpstoxAuthRenewal(self.platform)
        with patch.object(second,'_request',new=AsyncMock()) as request:
            await second.run_once();request.assert_not_awaited()
        self.link()
        with self.assertRaisesRegex(TradingError,'FENCE_LOST'):self.service._save(job,TOKEN,token_expiry(),'account-hash')
        self.assertEqual(self.store.list('broker_credentials'),[]);self.service.lease.release()

    async def test_expired_lease_and_owner_disable_reject_inflight_save(self):
        self.link();job=self.service._begin()
        with self.store.transaction() as tx:
            row=tx.get('service_leases',self.service.lease.name);row['expires_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put('service_leases',self.service.lease.name,row)
        with self.assertRaisesRegex(TradingError,'FENCE_LOST'):self.service._save(job,TOKEN,token_expiry(),'account-hash')
        self.service.lease.release()
        self.link();job=self.service._begin();self.service.disable('owner')
        with self.assertRaisesRegex(TradingError,'FENCE_LOST'):self.service._save(job,TOKEN,token_expiry(),'account-hash')
        self.assertEqual(self.store.list('broker_credentials'),[]);self.service.lease.release()

    async def test_provider_lookup_does_not_block_event_loop_or_retry_401(self):
        import threading,time
        thread_ids=[];seen=[]
        def provider():thread_ids.append(threading.get_ident());time.sleep(.05);return TOKEN
        adapter=UpstoxAdapter('',token_provider=provider);await adapter.close()
        def handle(request):seen.append(request);return httpx.Response(401,json={'status':'error'})
        adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            task=asyncio.create_task(adapter.health());await asyncio.sleep(.01)
            self.assertFalse(task.done());self.assertFalse((await task)['healthy'])
            self.assertEqual(len(seen),1);self.assertNotEqual(thread_ids[0],threading.get_ident())
        finally:await adapter.close()

    async def test_disable_retains_valid_token_and_stops_renewal(self):
        self.link();await self.mint();self.service.disable('owner')
        self.assertEqual(managed_credential(self.platform)['token'],TOKEN)
        self.expire()
        with patch.object(self.service,'_request',new=AsyncMock()) as request:
            state=await self.service.run_once();request.assert_not_awaited();self.assertFalse(state['enabled'])
        self.assertEqual(managed_credential(self.platform)['token'],'')

    async def test_env_opt_in_honours_disable_and_does_not_persist_login_settings(self):
        with patch.dict(os.environ,{'UPSTOX_AUTO_TOKEN_RENEWAL_ENABLED':'true','UPSTOX_API_KEY':API_KEY,'UPSTOX_LOGIN_PIN':PIN,'UPSTOX_TOTP_SECRET':SEED}):
            self.assertEqual((await self.mint())['state'],'AUTH_VALID')
            self.assertEqual(self.store.list('broker_auth_settings'),[])
            self.assertEqual(managed_credential(self.platform)['token'],TOKEN)
        self.assertIsNone(managed_credential(self.platform))

    async def test_paper_analytics_never_becomes_live_token(self):
        self.link();await self.mint()
        with self.store.transaction() as tx:
            tx.put('paper_credentials','UPSTOX_ANALYTICS',{'ciphertext':encrypt(b'paper-only-analytics'),'expires_at':(datetime.now(timezone.utc)+timedelta(days=300)).isoformat(),'credential_kind':'ANALYTICS'})
        venues=VenueService(self.platform)
        self.assertEqual(venues.upstox_credential()['token'],'paper-only-analytics')
        self.platform.mode=Mode.LIVE
        self.assertEqual(venues.upstox_credential()['token'],TOKEN)
        self.assertEqual(venues.upstox_credential()['credential_kind'],'DAILY')

    async def test_long_lived_adapter_reads_new_token_and_expiry_without_restart(self):
        self.link();await self.mint();self.platform.mode=Mode.LIVE
        adapter=VenueService(self.platform).adapter('UPSTOX');await adapter.close();seen=[]
        def handle(request):seen.append(request.headers['authorization']);return httpx.Response(200,json={'data':[]})
        adapter.client=httpx.AsyncClient(transport=httpx.MockTransport(handle))
        try:
            await adapter.get_positions()
            with self.store.transaction() as tx:
                row=tx.get('broker_credentials','UPSTOX');row['ciphertext']=encrypt(b'renewed-unit-test-token');tx.put('broker_credentials','UPSTOX',row)
            await adapter.get_positions();self.expire()
            with self.assertRaises(PermissionError):await adapter.get_positions()
            self.assertEqual(seen,['Bearer '+TOKEN,'Bearer renewed-unit-test-token'])
        finally:await adapter.close()


class AuthApiTests(AuthFixture,unittest.TestCase):
    def setUp(self):
        super().setUp();self.app=create_app(self.store,start_worker=False)
        self.app.state.auth.create_owner('owner',PASSWORD);self.client=TestClient(self.app)
        login=self.client.post('/auth/login',json={'username':'owner','password':PASSWORD})
        self.headers={'x-csrf-token':login.json()['csrf']}
        self.path='/venues/UPSTOX/auto-auth';self.payload={'api_key':API_KEY,'pin':PIN,'totp_secret':SEED,'enabled':True,'password':PASSWORD}

    def tearDown(self):self.client.close();super().tearDown()

    def test_owner_csrf_stepup_validation_and_secret_exports(self):
        self.assertEqual(self.client.post(self.path+'/configure',json=self.payload).status_code,403)
        self.assertEqual(self.client.post(self.path+'/configure',headers=self.headers,json={**self.payload,'password':'incorrect'}).status_code,403)
        for changes in ({'pin':'123'},{'totp_secret':'invalid!seedvalue'},{'extra':SEED}):
            response=self.client.post(self.path+'/configure',headers=self.headers,json={**self.payload,**changes})
            self.assertIn(response.status_code,(409,422));self.assertNotIn(SEED,response.text);self.assertNotIn(PIN,response.text)
        response=self.client.post(self.path+'/configure',headers=self.headers,json=self.payload)
        self.assertEqual(response.status_code,200,response.text)
        for secret in (API_KEY,PIN,SEED,PASSWORD):self.assertNotIn(secret,response.text)
        for collection in ('broker_auth_settings','broker_auth_status','broker_credentials'):
            self.assertEqual(self.client.get('/records/'+collection).status_code,404)
            self.assertEqual(self.client.get('/export/'+collection+'.csv').status_code,404)
        self.assertEqual(self.app.state.platform.mode,Mode.PAPER)
        self.assertEqual(self.client.post(self.path+'/disable',headers=self.headers,json={'password':PASSWORD}).status_code,200)
        self.client.cookies.clear();self.assertEqual(self.client.get(self.path).status_code,401)

    def test_link_changes_blocked_during_live_position_and_mfa_failure(self):
        with self.store.transaction() as tx:tx.put('live_positions','owned',{'venue':'UPSTOX','quantity':'1'})
        self.assertEqual(self.client.post(self.path+'/configure',headers=self.headers,json=self.payload).status_code,409)
        with patch.object(self.app.state.auth,'reauthenticate',return_value=False):
            for action in ('disable','renew'):
                self.assertEqual(self.client.post(self.path+'/'+action,headers=self.headers,json={'password':PASSWORD,'otp':'123456'}).status_code,403)
        self.assertEqual(self.store.list('broker_auth_settings'),[])

    def test_viewer_cannot_read_or_configure_connection(self):
        with self.store.transaction() as tx:
            user=tx.get('users','owner');user['role']='viewer';tx.put('users','owner',user)
            key=hashlib.sha256(self.client.cookies.get('trading_session').encode()).hexdigest()
            session=tx.get('sessions',key);session['role']='viewer';tx.put('sessions',key,session)
        self.assertEqual(self.client.get(self.path).status_code,403)
        self.assertEqual(self.client.post(self.path+'/configure',headers=self.headers,json=self.payload).status_code,403)

    def test_link_cannot_inherit_previous_live_account_permission(self):
        with self.store.transaction() as tx:
            tx.put('live_activations','UPSTOX',{'venue':'UPSTOX','enabled':True})
            tx.put('live_accounts','UPSTOX',{'venue':'UPSTOX','reconciled':True})
            tx.put('evidence','UPSTOX:compliance',{'id':'UPSTOX:compliance','venue':'UPSTOX','verified':True})
        response=self.client.post(self.path+'/configure',headers=self.headers,json=self.payload)
        self.assertEqual(response.status_code,200,response.text)
        self.assertFalse(self.store.read('live_activations','UPSTOX')['enabled'])
        self.assertFalse(self.store.read('live_accounts','UPSTOX')['reconciled'])
        self.assertFalse(self.store.read('evidence','UPSTOX:compliance')['verified'])
