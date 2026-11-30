import sys
from pathlib import Path
import tempfile
import unittest
from datetime import datetime, timedelta, timezone

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
from app.platform.engine import TradingPlatform
from app.platform.store import Store
from app.platform.reports import report, maintenance
from app.platform.contracts import TradingError


class ReportTests(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.store=Store(self.tmp.name+'/report.db')
        self.engine=TradingPlatform(self.store)

    def tearDown(self):
        self.tmp.cleanup()

    def test_unknown_starting_equity_and_tax_are_not_fabricated(self):
        result=report(self.engine,'monthly')
        self.assertIsNone(result['starting_equity'])
        self.assertIsNone(result['income_tax']['estimate'])
        self.assertEqual(result['operating_costs']['status'],'NOT_ESTIMATED')

    def test_period_reports_preserve_total_capital(self):
        for period in ('daily','rolling24','weekly','monthly'):
            self.assertEqual(report(self.engine,period)['ending_equity'],'2000')

    def test_invalid_period_rejected(self):
        with self.assertRaises(TradingError):
            report(self.engine,'guaranteed-profit')

    def test_maintenance_records_only_one_snapshot_per_minute(self):
        maintenance(self.engine)
        maintenance(self.engine)
        self.assertEqual(len(self.store.list('equity_history')),1)

    def test_audit_corruption_latches_reconciliation_control(self):
        with self.store.transaction() as tx:
            item=tx.get('audit','0000000000000001')
            item['action']='corrupted'
            tx.put('audit','0000000000000001',item)
        self.assertFalse(self.engine.reconcile()['healthy'])
        self.assertTrue(self.store.read('controls','GLOBAL')['latched'])


if __name__=='__main__':
    unittest.main()
