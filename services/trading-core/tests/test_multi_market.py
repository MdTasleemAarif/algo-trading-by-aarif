"""Explicit execution fixtures, not evidence of strategy profitability."""
import asyncio
from datetime import datetime,timedelta,timezone
from decimal import Decimal
import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import AsyncMock,patch
from uuid import uuid4

from app.platform.automation import AutomationWorker
from app.platform.contracts import DEFAULT_POLICY,TradingError
from app.platform.engine import TradingPlatform
from app.platform.market_selection import book_quality
from app.platform.portfolio import validate_watchlist
from app.platform.research import dataset,import_candles,promote_paper
from app.platform.store import Store,Transaction,canonical,now


class Markets:
    def __init__(self,platform):self.platform=platform;self.quoted=[]
    async def quote(self,venue,instrument):
        self.quoted.append((venue,instrument))
        return self.platform.ingest_quote({"venue":venue,"instrument_id":instrument,"bid":"100","ask":"100.02","available_quantity":"1000","event_id":uuid4().hex,"ts":now()})
    async def backfill(self,*args):return {"source":"TEST_FIXTURE"}
    async def calendar(self):
        day=datetime.now(timezone.utc).astimezone(__import__('zoneinfo').ZoneInfo('Asia/Kolkata')).date().isoformat()
        current=datetime.now(timezone.utc)
        with self.platform.store.transaction() as tx:
            tx.put('market_sessions',day,{'entry_start':(current-timedelta(hours=1)).isoformat(),'entry_end':(current+timedelta(hours=1)).isoformat(),'exit_start':(current+timedelta(hours=2)).isoformat()})


class MultiMarketTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.temporary=tempfile.TemporaryDirectory()
        self.store=Store(str(Path(self.temporary.name)/'paper.db'))
        self.platform=TradingPlatform(self.store)
        self.venues=Markets(self.platform)
        self.worker=AutomationWorker(self.platform,self.venues)
        self.patches=[patch('app.platform.operations.operations_once',new=AsyncMock()),patch('app.platform.news_pipeline.poll_news',new=AsyncMock()),patch('app.platform.training_jobs.schedule_training',new=AsyncMock())]
        for change in self.patches:change.start()

    async def asyncTearDown(self):
        await self.worker.stop()
        for change in reversed(self.patches):change.stop()
        self.temporary.cleanup()

    def prepare(self,count=10,venues=('COINDCX',)):
        selected=[]
        current=datetime.now(timezone.utc)
        end=current.replace(second=0,microsecond=0)-timedelta(minutes=current.minute%15)
        for venue in venues:
            for index in range(count):
                instrument=f'{venue}_{index:02d}'
                item={'venue':venue,'instrument_id':instrument,'timeframe':'15m'}
                self.platform.add_instrument({**item,'symbol':instrument,'tick_size':'0.01','qty_step':'0.001' if venue=='COINDCX' else '1','min_qty':'0.001' if venue=='COINDCX' else '1','min_notional':'10','metadata':{'pair':instrument}})
                rows=[{**item,'ts':(end-timedelta(minutes=15*(60-i))).isoformat(),'open':'100','high':'101','low':'99','close':'100','volume':'1000'} for i in range(60)]
                import_candles(self.store,rows,'SYNTHETIC_REPLAY','fixture')
                rows=dataset(self.store,venue,instrument,'15m')
                model={**item,'id':instrument,'status':'CANDIDATE','ts':now(),'live_eligible':False,'sources':['SYNTHETIC_REPLAY'],
                    'metrics':{'holdout_samples':100},'data_scope':{'first_ts':rows[0]['ts'],'last_ts':rows[-1]['ts']},'dataset_sha256':hashlib.sha256(canonical(rows).encode()).hexdigest()}
                with self.store.transaction() as tx:tx.put('models',model['id'],model)
                promote_paper(self.store,model['id'],'fixture')
                selected.append(item)
        with self.store.transaction() as tx:
            tx.put('configuration','automation',{'enabled':True,'watchlist':selected})
            tx.put('configuration','paper_portfolio',{'enabled':True,'max_positions_venue':2,'max_positions_total':2,'maximum_open_risk_pct':'0.50'})
        return selected

    @staticmethod
    def prediction(model,rows):
        number=int(model['instrument_id'].rsplit('_',1)[1])
        return {'model_id':model['id'],'data_cutoff':rows[-1]['available_at'],'ood':False,'probability_net_positive':.9,
                'expected_net_return_pct':.2+number/100,'drift_max_standard_deviations':1}

    async def test_twenty_instruments_are_evaluated_without_truncating_second_market(self):
        items=self.prepare(10,('COINDCX','UPSTOX'))
        with patch('app.platform.automation.model_predict',side_effect=lambda model,rows:{**self.prediction(model,rows),'probability_net_positive':.1,'expected_net_return_pct':-.5}):
            result=await self.worker.run_once()
        self.assertEqual(result['scanned_count'],20)
        self.assertEqual(len(result['outcomes']),20)
        self.assertEqual({(r['venue'],r['instrument']) for r in result['outcomes']},{(i['venue'],i['instrument_id']) for i in items})
        self.assertTrue(all(r['reason']=='NO_VALIDATED_EDGE' for r in result['outcomes']))
        self.assertEqual(self.store.list('orders'),[])
        self.assertEqual(self.store.list('live_orders'),[])

    async def test_heartbeat_keeps_a_long_history_download_on_the_original_fence(self):
        items=self.prepare(1)
        snapshot=self.worker._snapshot(items)
        snapshot['histories']={key:[] for key in snapshot['histories']}
        clock=[datetime.now(timezone.utc)]
        started=clock[0]
        renewed=asyncio.Event();loop=asyncio.get_running_loop()
        original=self.worker.leadership.renew;epochs=[]
        def observe(epoch):
            result=original(epoch);epochs.append(epoch)
            loop.call_soon_threadsafe(renewed.set)
            return result
        async def slow_download(*args):
            for seconds in (40,80,120):
                renewed.clear();clock[0]=started+timedelta(seconds=seconds)
                await asyncio.wait_for(renewed.wait(),2)
            return {}
        self.worker.lease_heartbeat_seconds=.01
        self.venues.backfill=slow_download
        with patch('app.platform.leadership.database_time',side_effect=lambda tx:clock[0]),patch('app.platform.automation.database_time',side_effect=lambda tx:clock[0]),patch.object(self.worker.leadership,'renew',side_effect=observe),patch.object(self.worker,'_snapshot',return_value=snapshot):
            result=await self.worker.run_once()
            self.assertTrue(self.worker.leadership.valid())
        self.assertEqual(result['scanned_count'],1)
        self.assertGreaterEqual(len(epochs),3)
        self.assertEqual(set(epochs),{self.worker._cycle_epoch})
        self.assertFalse(any(t.get_name()=='automation-lease-heartbeat' for t in asyncio.all_tasks()))
        self.assertEqual(self.store.list('orders'),[])

    async def test_paper_scan_avoids_a_lease_write_for_every_instrument(self):
        items=self.prepare(10)
        with patch.object(self.worker.leadership,'renew',wraps=self.worker.leadership.renew) as renew,patch('app.platform.automation.model_predict',side_effect=lambda model,rows:{**self.prediction(model,rows),'probability_net_positive':.1,'expected_net_return_pct':-.5}):
            result=await self.worker.run_once()
        self.assertEqual(result['scanned_count'],len(items))
        self.assertLess(renew.call_count,len(items))
        self.assertEqual(self.store.list('orders'),[])

    async def test_live_planning_retains_per_instrument_renewal(self):
        from app.platform.contracts import Mode
        items=self.prepare(3)
        self.platform.mode=Mode.LIVE
        self.worker.deployment=type('FixturePlanner',(),{'evaluate':AsyncMock(return_value={'decision':'NO_TRADE','reason':'LIVE_PLANNER_TEST_FIXTURE'})})()
        with patch.object(self.worker.leadership,'renew',wraps=self.worker.leadership.renew) as renew:
            result=await self.worker.run_once()
        self.assertEqual(result['scanned_count'],len(items))
        self.assertGreaterEqual(renew.call_count,len(items))
        self.assertEqual(self.store.list('live_orders'),[])

    async def test_genuinely_expired_cycle_cannot_reacquire_publish_or_trade(self):
        items=self.prepare(1)
        snapshot=self.worker._snapshot(items)
        snapshot['histories']={key:[] for key in snapshot['histories']}
        clock=[datetime.now(timezone.utc)]
        async def expired_download(*args):clock[0]+=timedelta(seconds=91);return {}
        self.venues.backfill=expired_download
        with patch('app.platform.leadership.database_time',side_effect=lambda tx:clock[0]),patch('app.platform.automation.database_time',side_effect=lambda tx:clock[0]),patch.object(self.worker,'_snapshot',return_value=snapshot):
            with self.assertRaisesRegex(TradingError,'AUTOMATION_FENCE_LOST'):
                await self.worker.run_once()
            row=self.store.read('service_leases','AUTOMATION')
            self.assertEqual(row['epoch'],self.worker._cycle_epoch)
            self.assertFalse(self.worker.leadership.valid())
        self.assertEqual(self.store.list('orders'),[])
        self.assertIsNone(self.store.read('worker_status','automation'))

    async def test_successor_status_is_not_overwritten_by_old_cycle_or_error(self):
        from app.platform.leadership import ServiceLease
        self.worker._cycle_epoch=self.worker.leadership.acquire()['epoch']
        with self.store.transaction() as tx:
            lease=tx.get('service_leases','AUTOMATION');lease['expires_at']=(datetime.now(timezone.utc)-timedelta(seconds=1)).isoformat();tx.put('service_leases','AUTOMATION',lease)
        successor=ServiceLease(self.store,'AUTOMATION','replacement-worker');successor.acquire()
        status={'enabled':True,'ts':now(),'outcomes':[],'scanned_count':20}
        with self.store.transaction() as tx:tx.put('worker_status','automation',status)
        with self.assertRaisesRegex(TradingError,'AUTOMATION_FENCE_LOST'):
            self.worker._save({'enabled':False,'ts':now(),'outcomes':[]})
        self.worker._record_failure(False,TradingError('AUTOMATION_FENCE_LOST'))
        self.assertEqual(self.store.read('worker_status','automation'),status)

    async def test_closed_stock_window_skips_history_and_retains_position_quotes(self):
        items=self.prepare(1,('UPSTOX',))
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):
            await self.worker.run_once()
            await self.worker.monitor_once()
        self.assertTrue(any(Decimal(p['quantity'])>0 for p in self.store.list('positions')))
        self.venues.quoted=[]
        self.venues.calendar=AsyncMock()
        self.venues.backfill=AsyncMock()
        current=datetime.now(timezone.utc)
        from zoneinfo import ZoneInfo
        day=current.astimezone(ZoneInfo('Asia/Kolkata')).date().isoformat()
        with self.store.transaction() as tx:
            tx.put('market_sessions',day,{'entry_start':(current-timedelta(hours=2)).isoformat(),'entry_end':(current-timedelta(hours=1)).isoformat(),'exit_start':(current+timedelta(hours=1)).isoformat()})
        snapshot=self.worker._snapshot(items)
        snapshot['histories']={key:[] for key in snapshot['histories']}
        with patch.object(self.worker,'_snapshot',return_value=snapshot):result=await self.worker.run_once()
        self.assertEqual(result['outcomes'][0]['reason'],'MARKET_CLOSED_OR_ENTRY_WINDOW_CLOSED')
        self.venues.backfill.assert_not_awaited()
        self.assertIn(('UPSTOX','UPSTOX_00'),self.venues.quoted)

    async def test_failed_heartbeat_blocks_entries_even_before_the_previous_ttl_ends(self):
        items=self.prepare(1)
        snapshot=self.worker._snapshot(items)
        self.worker._cycle_epoch=self.worker.leadership.acquire()['epoch']
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):outcome=self.worker._analyse(items[0],snapshot)
        with patch.object(self.worker.leadership,'renew',side_effect=RuntimeError('database unavailable')):
            with self.assertRaisesRegex(TradingError,'AUTOMATION_FENCE_LOST'):
                self.worker._renew_cycle(self.worker._cycle_epoch)
        self.assertTrue(self.worker.leadership.valid())
        with self.assertRaisesRegex(TradingError,'AUTOMATION_FENCE_LOST'):
            await self.worker._submit(items[0],outcome)
        self.assertEqual(self.store.list('orders'),[])

    async def test_error_status_retains_last_completed_scan_timestamp(self):
        self.worker._cycle_epoch=self.worker.leadership.acquire()['epoch']
        completed=now()
        with self.store.transaction() as tx:tx.put('worker_status','automation',{'ts':completed,'enabled':True,'outcomes':[]})
        self.worker._record_failure(False,TradingError('AUTOMATION_FENCE_LOST'))
        self.assertEqual(self.store.read('worker_status','automation')['last_successful_at'],completed)
        self.worker._record_failure(False,TradingError('AUTOMATION_FENCE_LOST'))
        self.assertEqual(self.store.read('worker_status','automation')['last_successful_at'],completed)

    async def test_status_write_failure_does_not_terminate_worker_retries(self):
        class FastEvent:
            stopped=False
            def is_set(self):return self.stopped
            def set(self):self.stopped=True
            async def wait(self):await asyncio.sleep(0);return self.stopped
        self.worker._ensure_async_primitives()
        self.worker.stop_event=FastEvent()
        calls=[]
        async def cycle():
            calls.append(1)
            if len(calls)==1:raise TradingError('TEST_DATABASE_OUTAGE')
            self.worker.stop_event.set()
        with patch.object(self.worker,'run_once',side_effect=cycle),patch.object(self.worker,'monitor_once',new=AsyncMock()),patch.object(self.worker,'_record_failure',side_effect=RuntimeError('TEST_STATUS_STORE_UNAVAILABLE')):
            await self.worker.start()
            await asyncio.wait_for(self.worker.task,2)
        self.assertEqual(len(calls),2)

    async def test_ranked_signals_can_open_two_crypto_positions_within_shared_capital(self):
        self.prepare()
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):
            result=await self.worker.run_once()
            await self.worker.monitor_once()
        positions=[p for p in self.store.list('positions') if Decimal(p['quantity'])>0]
        self.assertEqual(len(positions),2)
        self.assertEqual({p['instrument_id'] for p in positions},{'COINDCX_09','COINDCX_08'})
        self.assertLessEqual(sum(Decimal(p['quantity'])*Decimal(p['average_entry']) for p in positions),Decimal('500'))
        self.assertTrue(all(Decimal(o['planned_risk'])<=Decimal('2.50') for o in self.store.list('orders') if o['side']=='BUY'))
        self.assertEqual(sum(r['reason']=='PORTFOLIO_CAPACITY_REACHED' for r in result['outcomes']),8)
        self.assertEqual(DEFAULT_POLICY['max_positions_venue'],1)  # Live policy unchanged.
        self.assertTrue(self.platform.reconcile()['healthy'])
        self.assertEqual(self.store.list('live_orders'),[])

    async def test_generation_cache_reuses_history_and_refreshes_a_verified_repair(self):
        items=self.prepare(3)
        first=self.worker._snapshot(items)
        original=Transaction.sql;queries=[]
        def observe(tx,query,args=()):queries.append(query);return original(tx,query,args)
        with patch.object(Transaction,'sql',observe):second=self.worker._snapshot(items)
        self.assertEqual(first['histories'],second['histories'])
        self.assertFalse(any('ORDER BY record_key DESC LIMIT' in q for q in queries))
        row=first['histories'][('COINDCX','COINDCX_00','15m')][-1]
        import_candles(self.store,[{**row,'volume':'9999'}],'VENUE_BACKFILL','test')
        refreshed=self.worker._snapshot(items)
        self.assertEqual(refreshed['histories'][('COINDCX','COINDCX_00','15m')][-1]['volume'],'9999')
        self.assertNotIn('COINDCX_00',{m['id'] for m in refreshed['models']})

    async def test_protection_can_close_positions_while_history_refresh_is_waiting(self):
        self.prepare(2)
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):
            await self.worker.run_once()
        await self.worker.monitor_once()
        started=asyncio.Event();release=asyncio.Event()
        async def slow_backfill(*args):started.set();await release.wait();return {}
        self.venues.backfill=slow_backfill
        original=self.worker._snapshot
        def old_history(items):
            snapshot=original(items)
            snapshot['histories']={key:[{**r,'ts':(aware(r['ts'])-timedelta(hours=2)).isoformat(),'available_at':(aware(r['available_at'])-timedelta(hours=2)).isoformat()} for r in rows] for key,rows in snapshot['histories'].items()}
            return snapshot
        async def target_quote(venue,instrument):
            return self.platform.ingest_quote({'venue':venue,'instrument_id':instrument,'bid':'103','ask':'103.02','available_quantity':'1000','event_id':uuid4().hex,'ts':now()})
        from app.platform.contracts import aware
        with patch.object(self.worker,'_snapshot',side_effect=old_history):
            scan=asyncio.create_task(self.worker.run_once())
            try:
                await asyncio.wait_for(started.wait(),3)
                self.venues.quote=target_quote
                await self.worker.monitor_once()
                self.assertFalse(scan.done())
                self.assertEqual(len(self.store.list('trades')),2)
            finally:
                release.set()
                await scan
        self.assertEqual(self.store.list('live_orders'),[])

    async def test_pause_after_signal_analysis_cannot_authorize_entry(self):
        items=self.prepare(1)
        snapshot=self.worker._snapshot(items)
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):outcome=self.worker._analyse(items[0],snapshot)
        with self.store.transaction() as tx:tx.put('configuration','automation',{'enabled':False,'watchlist':items})
        result=await self.worker._submit(items[0],outcome)
        self.assertEqual(result['reason'],'PAPER_MODEL_OR_AUTOMATION_NOT_CURRENT')
        self.assertEqual(self.store.list('orders'),[])

    async def test_history_changed_after_analysis_cannot_submit_an_order(self):
        items=self.prepare(1)
        self.worker._cycle_epoch=self.worker.leadership.acquire()['epoch']
        snapshot=self.worker._snapshot(items)
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):outcome=self.worker._analyse(items[0],snapshot)
        # A new bar changes live inputs without changing captured training data.
        from app.platform.research import touch_candle_generation
        with self.store.transaction() as tx:touch_candle_generation(tx,'COINDCX','COINDCX_00','15m')
        with self.assertRaisesRegex(TradingError,'MARKET_HISTORY_CHANGED_AFTER_ANALYSIS'):
            await self.worker._submit(items[0],outcome)
        self.assertEqual(self.store.list('orders'),[])

    async def test_replaced_worker_cannot_submit_its_ranked_signal(self):
        items=self.prepare(1)
        self.worker._cycle_epoch=self.worker.leadership.acquire()['epoch']
        snapshot=self.worker._snapshot(items)
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):outcome=self.worker._analyse(items[0],snapshot)
        with self.store.transaction() as tx:
            row=tx.get('service_leases','AUTOMATION');row['owner']='successor'
            tx.put('service_leases','AUTOMATION',row)
        with self.assertRaisesRegex(TradingError,'AUTOMATION_FENCE_LOST'):
            await self.worker._submit(items[0],outcome)
        self.assertEqual(self.store.list('orders'),[])

    async def test_combined_stop_risk_reduces_a_second_order_without_increasing_capital(self):
        items=self.prepare(2)
        with self.store.transaction() as tx:
            tx.put('configuration','paper_portfolio',{'enabled':True,'max_positions_venue':2,'max_positions_total':2,'maximum_open_risk_pct':'0.25'})
        with patch('app.platform.automation.model_predict',side_effect=self.prediction):
            await self.worker.run_once()
        await self.worker.monitor_once()
        orders=[o for o in self.store.list('orders') if o['side']=='BUY']
        self.assertGreaterEqual(len(orders),1)
        # Better actual entry fills can release planned risk. Close at each
        # configured stop and verify total loss including both-side fees/slip.
        for position in self.store.list('positions'):
            if Decimal(position['quantity'])<=0:continue
            self.platform.ingest_quote({'venue':position['venue'],'instrument_id':position['instrument_id'],
                'bid':position['stop_price'],'ask':str(Decimal(position['stop_price'])+Decimal('.02')),
                'available_quantity':'1000','event_id':uuid4().hex,'ts':now()})
        self.assertEqual(len(self.store.list('trades')),len(orders))
        self.assertLessEqual(-sum(Decimal(t['net_pnl']) for t in self.store.list('trades')),Decimal('2.50'))
        self.assertEqual(sum(Decimal(a['initial_capital']) for a in self.store.list('accounts')),Decimal('2000'))

    async def test_pending_entries_share_the_same_open_risk_cap(self):
        items=self.prepare(2)
        with self.store.transaction() as tx:
            tx.put('configuration','paper_portfolio',{'enabled':True,'max_positions_venue':2,'max_positions_total':2,'maximum_open_risk_pct':'0.25'})
        for item in items:await self.venues.quote(item['venue'],item['instrument_id'])
        for item in items:
            self.platform.request_entry({**item,'request_id':uuid4().hex,'limit_price':'100.13','quantity':'10','stop_price':'99.62','target_price':'101.13','model_version':item['instrument_id']})
        orders=self.store.list('orders')
        self.assertGreaterEqual(len(orders),1)
        self.assertLessEqual(sum(Decimal(o['planned_risk']) for o in orders),Decimal('2.50'))
        self.assertEqual(self.store.list('fills'),[])


class WatchlistAndAuditTests(unittest.TestCase):
    def test_per_market_limits_and_duplicate_validation(self):
        good=[{'venue':v,'instrument_id':str(i),'timeframe':'15m'} for v in ('COINDCX','UPSTOX') for i in range(10)]
        self.assertEqual(validate_watchlist(good),{'COINDCX':10,'UPSTOX':10})
        for bad in (good+[{'venue':'COINDCX','instrument_id':'11'}],good[:10]+[{'venue':'COINDCX','instrument_id':'11'}],[good[0],good[0]]):
            with self.assertRaises(TradingError):validate_watchlist(bad)

    def test_wide_book_can_be_observed_but_never_passes_execution_spread_screen(self):
        book={'bids':{'100':'1000'},'asks':{'102':'1000'},'timestamp':int(datetime.now(timezone.utc).timestamp()*1000)}
        self.assertEqual(book_quality(book,DEFAULT_POLICY,enforce_spread=False)['spread_pct'],Decimal('2.00'))
        with self.assertRaisesRegex(TradingError,'SPREAD_TOO_WIDE'):book_quality(book,DEFAULT_POLICY)

    def test_batched_audit_chain_is_contiguous_and_rolls_back(self):
        with tempfile.TemporaryDirectory() as temporary:
            store=Store(str(Path(temporary)/'audit.db'))
            with store.transaction() as tx:
                tx.event('test','FIRST',{})
                tx.events('test',[('PAIR_CHECKED',{'i':i}) for i in range(20)])
                tx.event('test','LAST',{})
            self.assertTrue(store.integrity()['healthy'])
            self.assertEqual(store.integrity()['events'],22)
            with self.assertRaises(RuntimeError):
                with store.transaction() as tx:
                    tx.events('test',[('ABORTED',{})]);raise RuntimeError('test rollback')
            self.assertTrue(store.integrity()['healthy'])
            self.assertEqual(store.integrity()['events'],22)


if __name__=='__main__':unittest.main()
