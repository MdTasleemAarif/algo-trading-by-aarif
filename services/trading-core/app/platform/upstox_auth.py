"""Official PIN/TOTP renewal, encrypted storage and bounded retry ownership.

This manages authentication only. It never activates LIVE or retries an order.
"""
import asyncio
import base64
from datetime import datetime,timedelta,timezone
from email.utils import parsedate_to_datetime
import hashlib
import json
import os
import re
from uuid import uuid4
from zoneinfo import ZoneInfo

import httpx

from app.platform.contracts import Mode,TradingError,aware,money
from app.platform.leadership import ServiceLease,database_time
from app.platform.security import totp
from app.platform.store import canonical
from app.platform.vault import decrypt,encrypt

IST=ZoneInfo('Asia/Kolkata')
AUTH_URL='https://api.upstox.com/v2/totp-login/authorization/token'
PROFILE_URL='https://api.upstox.com/v2/user/profile'


def settings(api_key,pin,secret):
    key=api_key.strip();seed=re.sub(r'\s+','',secret).upper().rstrip('=')
    if not 8<=len(key)<=200 or any(c.isspace() for c in key) or not re.fullmatch(r'[0-9]{6}',pin):
        raise TradingError('INVALID_UPSTOX_LOGIN_SETTINGS')
    if not 16<=len(seed)<=128 or not re.fullmatch('[A-Z2-7]+',seed):raise TradingError('INVALID_UPSTOX_TOTP_SETUP_SECRET')
    seed+='='*(-len(seed)%8)
    try:
        if len(base64.b32decode(seed))<10:raise ValueError()
    except Exception:raise TradingError('INVALID_UPSTOX_TOTP_SETUP_SECRET') from None
    return {'api_key':key,'pin':pin,'totp_secret':seed}


def configuration(tx):
    saved=tx.get('broker_auth_settings','UPSTOX')
    if saved:return saved
    enabled=os.getenv('UPSTOX_AUTO_TOKEN_RENEWAL_ENABLED','false').lower()=='true'
    if not enabled:return {'enabled':False,'configured':False,'generation':'UNCONFIGURED','source':'ENVIRONMENT'}
    values=settings(os.getenv('UPSTOX_API_KEY',''),os.getenv('UPSTOX_LOGIN_PIN',''),os.getenv('UPSTOX_TOTP_SECRET',''))
    return {'enabled':True,'configured':True,'generation':hashlib.sha256(canonical(values).encode()).hexdigest(),
            'ciphertext':encrypt(canonical(values).encode()),'source':'ENVIRONMENT'}


def managed_credential(platform):
    """A managed expired/pending token fails closed; never substitute Analytics."""
    with platform.store.transaction(False) as tx:
        tx.prefetch(('broker_auth_settings','broker_credentials'))
        config=configuration(tx)
        if not config.get('configured'):return None
        record=tx.get('broker_credentials','UPSTOX',{})
    expiry=record.get('expires_at','') if record.get('generation')==config['generation'] else ''
    token=decrypt(record['ciphertext']).decode() if expiry and aware(expiry)>datetime.now(timezone.utc) else ''
    return {'token':token,'expires_at':expiry,'credential_kind':'DAILY','source':'ENCRYPTED_AUTOMATIC_RENEWAL'}


class UpstoxAuthRenewal:
    poll_seconds=30
    retry_seconds=300
    maximum_attempts=3

    def __init__(self,platform):
        self.platform,self.store=platform,platform.store
        self.lease=ServiceLease(self.store,'UPSTOX_AUTH_RENEWAL',ttl_seconds=90)
        self.task=None;self.stop_event=None;self.run_lock=None;self.lease_acquired=False

    def configure(self,api_key,pin,secret,enabled,actor):
        values=settings(api_key,pin,secret);encrypted=encrypt(canonical(values).encode())
        with self.store.transaction() as tx:
            # Changing the linked identity while managing a position is unsafe.
            if any(p.get('venue')=='UPSTOX' and money(p.get('quantity',0))!=0 for p in tx.all('live_positions')) or any(j.get('venue')=='UPSTOX' and j.get('state') not in {'CLOSED','ABORTED'} for j in tx.all('live_jobs')) or any(o.get('venue')=='UPSTOX' and o.get('state') not in {'FILLED','CANCELLED','REJECTED','EXPIRED'} for o in tx.all('live_orders')):
                raise TradingError('UPSTOX_LINK_CHANGE_REQUIRES_FLAT_LIVE_ACCOUNT')
            old=tx.get('broker_auth_settings','UPSTOX',{})
            fingerprint=hashlib.sha256(values['api_key'].encode()).hexdigest()
            current=database_time(tx)
            record={'configured':True,'enabled':bool(enabled),'generation':uuid4().hex,'ciphertext':encrypted,
                    'api_key_hash':fingerprint,'account_hash':old.get('account_hash') if old.get('api_key_hash')==fingerprint else None,
                    'source':'OWNER_ENCRYPTED_LINK','updated_at':current.isoformat()}
            tx.put('broker_auth_settings','UPSTOX',record)
            tx.put('broker_auth_status','UPSTOX',{'state':'WAITING_FOR_RENEWAL' if enabled else 'DISABLED','generation':record['generation'],'attempts':0})
            # A new identity must not inherit an old account's live permission.
            activation=tx.get('live_activations','UPSTOX')
            if activation:
                activation.update(enabled=False,reason='UPSTOX_AUTH_LINK_CHANGED')
                tx.put('live_activations','UPSTOX',activation)
            account=tx.get('live_accounts','UPSTOX')
            if account:
                account.update(reconciled=False,reasons=['UPSTOX_AUTH_LINK_CHANGED'])
                tx.put('live_accounts','UPSTOX',account)
            if old.get('api_key_hash')!=fingerprint:
                for review in tx.all('evidence'):
                    if review.get('venue')=='UPSTOX':
                        review.update(verified=False,invalidation_reason='UPSTOX_AUTH_LINK_CHANGED')
                        tx.put('evidence',review['id'],review)
            tx.event(actor,'UPSTOX_AUTOMATIC_AUTH_CONFIGURED',{'enabled':bool(enabled),'source':'OWNER_ENCRYPTED_LINK'})
        return self.status()

    def disable(self,actor):
        with self.store.transaction() as tx:
            config=configuration(tx)
            config.update(enabled=False,source='OWNER_ENCRYPTED_LINK')
            tx.put('broker_auth_settings','UPSTOX',config)
            tx.event(actor,'UPSTOX_AUTOMATIC_AUTH_DISABLED',{})
        return self.status()

    def status(self):
        with self.store.transaction(False) as tx:
            tx.prefetch(('broker_auth_settings','broker_auth_status','broker_credentials'))
            try:config=configuration(tx)
            except TradingError as error:return {'configured':False,'enabled':False,'state':'CONFIGURATION_REQUIRED','reason':error.code}
            record=tx.get('broker_credentials','UPSTOX',{});state=tx.get('broker_auth_status','UPSTOX',{})
            if state.get('generation')!=config.get('generation'):state={}
            current=database_time(tx)
            matching=record.get('generation')==config.get('generation')
            expiry=record.get('expires_at') if matching else None
            valid=bool(expiry and aware(expiry)>current)
            public={k:state.get(k) for k in ('state','reason','last_attempt_at','last_success_at','retry_at','attempts','blocked') if k in state}
            public.update(configured=bool(config.get('configured')),enabled=bool(config.get('enabled')),source=config.get('source'),
                          token_valid=valid,expires_at=expiry,renewal_policy='AUTOMATIC_OFFICIAL_PIN_TOTP',live_activated=False)
            if not config.get('enabled'):public['state']='DISABLED'
            elif valid:public['state']='AUTH_VALID'
            elif state.get('attempt_day')==current.astimezone(IST).date().isoformat() and state.get('attempts',0)>=self.maximum_attempts and not state.get('blocked'):public['state']='DAILY_RETRY_LIMIT_REACHED'
            elif not public.get('state'):public['state']='WAITING_FOR_RENEWAL'
            return public

    def _fence(self,tx,job):
        tx.prefetch(('service_leases','broker_auth_settings','broker_auth_status'))
        lease=tx.get('service_leases',self.lease.name,{})
        state=tx.get('broker_auth_status','UPSTOX',{})
        config=configuration(tx)
        if (lease.get('owner'),lease.get('epoch'))!=(self.lease.owner,job['epoch']) or not lease.get('expires_at') or aware(lease['expires_at'])<=database_time(tx) or state.get('attempt_id')!=job['attempt_id'] or not config.get('enabled') or config.get('generation')!=job['generation']:
            raise TradingError('UPSTOX_AUTH_RENEWAL_FENCE_LOST')
        return config

    def _begin(self):
        with self.store.transaction(False) as tx:
            config=configuration(tx)
            if not config.get('enabled'):return None
            token=tx.get('broker_credentials','UPSTOX',{});current=database_time(tx)
            if token.get('generation')==config['generation'] and token.get('expires_at') and aware(token['expires_at'])>current:return None
        self.lease.acquire()
        self.lease_acquired=True
        with self.store.transaction() as tx:
            tx.prefetch(('broker_auth_settings','broker_auth_status','broker_credentials'))
            config=configuration(tx);current=database_time(tx)
            if not config.get('enabled'):return None
            token=tx.get('broker_credentials','UPSTOX',{})
            if token.get('generation')==config['generation'] and token.get('expires_at') and aware(token['expires_at'])>current:return None
            state=tx.get('broker_auth_status','UPSTOX',{})
            if state.get('generation')!=config['generation']:state={}
            if state.get('blocked') or state.get('retry_at') and aware(state['retry_at'])>current:return None
            day=current.astimezone(IST).date().isoformat()
            attempts=state.get('attempts',0) if state.get('attempt_day')==day else 0
            if attempts>=self.maximum_attempts:return None
            local=current.astimezone(IST)
            reset=local.replace(hour=3,minute=30,second=0,microsecond=0)
            if abs((local-reset).total_seconds())<60:return None
            values=json.loads(decrypt(config['ciphertext']))
            values=settings(values['api_key'],values['pin'],values['totp_secret'])
            job={'attempt_id':uuid4().hex,'generation':config['generation'],'epoch':self.lease.epoch,'started_at':current.isoformat()}
            state.update(state='REQUESTING_TOKEN',generation=job['generation'],attempt_id=job['attempt_id'],attempt_day=day,attempts=attempts+1,
                         last_attempt_at=current.isoformat(),retry_at=(current+timedelta(seconds=self.retry_seconds)).isoformat(),blocked=False)
            state.pop('reason',None)
            tx.put('broker_auth_status','UPSTOX',state)
            tx.event('upstox-auth','UPSTOX_AUTH_RENEWAL_REQUESTED',{'attempt':attempts+1,'day':day})
            return {**job,'secrets':values,'account_hash':config.get('account_hash') or (token.get('account_hash') if token.get('generation')==config['generation'] else None)}

    async def _request(self,job):
        values=job['secrets'];current=datetime.now(timezone.utc)
        code=totp(values['totp_secret'],int(current.timestamp())//30)
        async with httpx.AsyncClient(timeout=10,trust_env=False,follow_redirects=False) as client:
            response=await client.post(AUTH_URL,headers={'Accept':'application/json','x-api-key':values['api_key']},json={'pin':values['pin'],'totp':code})
            if not response.is_success:
                try:error_code=response.json().get('errors',[{}])[0].get('errorCode')
                except (ValueError,AttributeError,IndexError,TypeError):error_code=None
                reason={'UDAPI100098':'UPSTOX_TOTP_NOT_ENABLED','UDAPI100101':'UPSTOX_INDIVIDUAL_APP_REQUIRED','UDAPI100099':'UPSTOX_AUTH_SERVICE_RATE_LIMITED'}.get(error_code)
                raise TradingError(reason or ('UPSTOX_AUTOMATIC_LOGIN_REJECTED' if response.status_code in {400,401,403,404} else 'UPSTOX_AUTH_SERVICE_UNAVAILABLE'))
            if response.headers.get('Date'):
                try:drift=abs((parsedate_to_datetime(response.headers['Date'])-datetime.now(timezone.utc)).total_seconds())
                except Exception:raise TradingError('UPSTOX_AUTH_CLOCK_UNVERIFIED') from None
                if drift>30:raise TradingError('UPSTOX_AUTH_CLOCK_SKEW')
            try:payload=response.json()
            except ValueError:raise TradingError('UPSTOX_AUTH_INVALID_RESPONSE') from None
            if not isinstance(payload,dict):raise TradingError('UPSTOX_AUTH_INVALID_RESPONSE')
            token=payload.get('access_token')
            if not isinstance(token,str) or not 20<=len(token)<=8192 or any(c.isspace() for c in token):raise TradingError('UPSTOX_AUTH_INVALID_RESPONSE')
            from app.platform.venues import token_expiry
            expiry=token_expiry()
            try:
                pieces=token.split('.')
                if len(pieces)==3:
                    claims=json.loads(base64.urlsafe_b64decode(pieces[1]+'='*(-len(pieces[1])%4)))
                    if 'exp' in claims:
                        if isinstance(claims['exp'],bool):raise ValueError()
                        expiry=datetime.fromtimestamp(float(claims['exp']),timezone.utc)
            except Exception:raise TradingError('UPSTOX_AUTH_INVALID_EXPIRY') from None
            if not datetime.now(timezone.utc)<expiry<=token_expiry()+timedelta(seconds=1):raise TradingError('UPSTOX_AUTH_INVALID_EXPIRY')
            profile=await client.get(PROFILE_URL,headers={'Accept':'application/json','Authorization':'Bearer '+token})
            if not profile.is_success:raise TradingError('UPSTOX_AUTH_PROFILE_REJECTED')
            try:data=profile.json().get('data',{})
            except (ValueError,AttributeError):raise TradingError('UPSTOX_AUTH_PROFILE_REJECTED') from None
            if not isinstance(data,dict):raise TradingError('UPSTOX_AUTH_PROFILE_REJECTED')
            user_id=data.get('user_id')
            if not isinstance(user_id,str) or not user_id.strip() or data.get('is_active') is False:raise TradingError('UPSTOX_AUTH_PROFILE_REJECTED')
            account_hash=hashlib.sha256(user_id.encode()).hexdigest()
            if job.get('account_hash') and job['account_hash']!=account_hash:raise TradingError('UPSTOX_AUTH_ACCOUNT_CHANGED')
            return token,expiry,account_hash

    def _save(self,job,token,expiry,account_hash):
        ciphertext=encrypt(token.encode())
        with self.store.transaction() as tx:
            config=self._fence(tx,job);current=database_time(tx)
            if expiry<=current:raise TradingError('UPSTOX_AUTH_INVALID_EXPIRY')
            config['account_hash']=account_hash
            # Environment bootstrap must continue to respect its enable flag.
            if config.get('source')!='ENVIRONMENT':tx.put('broker_auth_settings','UPSTOX',config)
            tx.put('broker_credentials','UPSTOX',{'ciphertext':ciphertext,'expires_at':expiry.isoformat(),'generation':job['generation'],'account_hash':account_hash,'verified_at':current.isoformat()})
            state=tx.get('broker_auth_status','UPSTOX');state.update(state='AUTH_VALID',last_success_at=current.isoformat(),blocked=False)
            state.pop('reason',None);state.pop('retry_at',None)
            tx.put('broker_auth_status','UPSTOX',state)
            tx.event('upstox-auth','UPSTOX_AUTH_RENEWED',{'expires_at':expiry.isoformat(),'account_verified':True})

    def _failure(self,job,reason):
        with self.store.transaction() as tx:
            try:self._fence(tx,job)
            except TradingError:return
            state=tx.get('broker_auth_status','UPSTOX')
            blocked=reason in {'UPSTOX_AUTOMATIC_LOGIN_REJECTED','UPSTOX_TOTP_NOT_ENABLED','UPSTOX_INDIVIDUAL_APP_REQUIRED','UPSTOX_AUTH_PROFILE_REJECTED','UPSTOX_AUTH_ACCOUNT_CHANGED','UPSTOX_AUTH_INVALID_RESPONSE','UPSTOX_AUTH_INVALID_EXPIRY','UPSTOX_AUTH_CLOCK_SKEW','UPSTOX_AUTH_CLOCK_UNVERIFIED'}
            state.update(state='OWNER_REVIEW_REQUIRED' if blocked else 'RETRY_WAIT',reason=reason,blocked=blocked)
            tx.put('broker_auth_status','UPSTOX',state)
            tx.event('upstox-auth','UPSTOX_AUTH_RENEWAL_FAILED',{'reason':reason,'blocked':blocked})

    async def run_once(self):
        if self.run_lock is None:self.run_lock=asyncio.Lock()
        if self.run_lock.locked():return {'state':'RENEWAL_IN_PROGRESS'}
        async with self.run_lock:
            job=None;self.lease_acquired=False
            try:
                if self.platform.mode not in {Mode.PAPER,Mode.SHADOW,Mode.LIVE,Mode.LIVE_CANARY}:return {'state':'MODE_DISABLED'}
                job=await asyncio.to_thread(self._begin)
                if job:
                    token,expiry,account_hash=await self._request(job)
                    await asyncio.to_thread(self._save,job,token,expiry,account_hash)
            except asyncio.CancelledError:
                if job:await asyncio.to_thread(self._failure,job,'UPSTOX_AUTH_RENEWAL_INTERRUPTED')
                raise
            except Exception as error:
                if job:await asyncio.to_thread(self._failure,job,getattr(error,'code','UPSTOX_AUTH_TEMPORARILY_UNAVAILABLE'))
            finally:
                if self.lease_acquired:
                    await asyncio.to_thread(self.lease.release)
                    self.lease_acquired=False
        return await asyncio.to_thread(self.status)

    async def _loop(self):
        while not self.stop_event.is_set():
            try:await self.run_once()
            except Exception:pass  # A persistence failure cannot authorize trading.
            try:await asyncio.wait_for(self.stop_event.wait(),self.poll_seconds)
            except asyncio.TimeoutError:pass

    async def start(self):
        if self.task and not self.task.done():return
        self.stop_event=asyncio.Event();self.task=asyncio.create_task(self._loop())

    async def stop(self):
        if self.task and not self.task.done():
            self.stop_event.set();self.task.cancel()
            try:await self.task
            except asyncio.CancelledError:pass
