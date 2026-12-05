from datetime import datetime, timedelta, timezone
import json
import unittest

from app.platform.analysis_api import resample
from app.platform.contracts import TradingError
from app.platform.technical_analysis import analyse, candle_patterns


def history(count=260,flat=False):
    start=datetime(2026,1,1,tzinfo=timezone.utc)
    rows=[]
    for i in range(count):
        price=100 if flat else 100+i*.1
        stamp=start+timedelta(minutes=15*i)
        rows.append({"venue":"COINDCX","instrument_id":"TESTINR","timeframe":"15m","ts":stamp.isoformat(),"available_at":(stamp+timedelta(minutes=15)).isoformat(),"open":str(price),"high":str(price+1),"low":str(price-1),"close":str(price if flat else price+.2),"volume":"100","source":"SYNTHETIC_TEST_FIXTURE"})
    return rows


class TechnicalTests(unittest.TestCase):
    def test_constant_prices_have_finite_neutral_indicators(self):
        result=analyse(history(flat=True))
        self.assertEqual(result["indicators"]["rsi14"],50)
        self.assertEqual(result["indicators"]["macd"],0)
        self.assertEqual(result["indicators"]["cci20"],0)
        self.assertEqual(result["indicators"]["atr14"],2)
        self.assertEqual(result["volume"]["anchored_vwap"],100)
        for name in ("ema9","ema20","ema50","ema100","ema200","sma20"):
            self.assertAlmostEqual(result["indicators"][name],100)
        self.assertFalse(result["execution_authority"])
        self.assertIsNone(result["volume"]["cvd"])
        json.dumps(result,allow_nan=False)

    def test_rising_prices_have_uptrend_and_rsi_but_no_certainty_claim(self):
        result=analyse(history())
        self.assertEqual(result["trend"]["direction"],"UPTREND")
        self.assertGreater(result["indicators"]["rsi14"],70)
        self.assertEqual(result["sources"],["SYNTHETIC_TEST_FIXTURE"])
        self.assertTrue(all(p["status"]=="CANDIDATE" for p in result["candlestick_patterns"]))

    def test_future_candles_never_change_historical_result(self):
        rows=history();cutoff=datetime.fromisoformat(rows[-2]["available_at"])
        expected=analyse(rows[:-1],as_of=cutoff)
        rows[-1].update(high="100000",close="99999")
        self.assertEqual(analyse(rows,as_of=cutoff),expected)

    def test_invalid_ohlcv_and_duplicate_timestamps_are_rejected(self):
        rows=history();rows[-1]["low"]="999999"
        with self.assertRaisesRegex(TradingError,"INVALID_OHLCV"):analyse(rows)
        rows=history();rows.append(dict(rows[-1]))
        with self.assertRaisesRegex(TradingError,"DUPLICATE_ANALYSIS_CANDLES"):analyse(rows)

    def test_partial_or_gapped_crypto_buckets_are_never_filled(self):
        rows=history(8)
        complete=resample(rows,900,3600,"1h")
        self.assertEqual(len(complete),2)
        self.assertEqual(complete[0]["volume"],"400.0")
        self.assertEqual(len(resample(rows[1:],900,3600,"1h")),1)
        self.assertEqual(len(resample(rows[:2]+rows[3:],900,3600,"1h")),1)
        self.assertEqual(complete[0]["lineage_sources"],["SYNTHETIC_TEST_FIXTURE"])

    def test_pivot_needs_subsequent_closed_bars(self):
        rows=history();rows[-1]["high"]="500"
        result=analyse(rows)
        self.assertFalse(any(p["ts"]==rows[-1]["ts"] for p in result["levels"]["confirmed_swing_highs"]))

    def test_hammer_candidate_uses_prior_downtrend(self):
        rows=history(60)
        for i,r in enumerate(rows[-12:]):r.update(open=str(120-i),high=str(121-i),low=str(119-i),close=str(120-i))
        rows[-1].update(open="109",close="109.2",high="109.3",low="107")
        names={p["name"] for p in candle_patterns(rows)}
        self.assertIn("hammer",names)

    def test_named_candlestick_fixtures(self):
        def bar(o,c,h=None,l=None):return {"open":str(o),"close":str(c),"high":str(max(o,c)+.2 if h is None else h),"low":str(min(o,c)-.2 if l is None else l),"volume":"100"}
        bull=bar(100,102);bear=bar(103,100)
        fixtures={
            "bullish_engulfing":("down",[bar(103,100),bar(102,100),bar(99.8,103)]),
            "bearish_engulfing":("up",[bull,bar(100,102),bar(102.2,99.8)]),
            "bullish_harami":("down",[bear,bar(103,99),bar(100,102)]),
            "bearish_harami":("up",[bull,bar(99,103),bar(102,100)]),
            "bullish_marubozu":("down",[bear,bear,bar(100,105,105.1,99.9)]),
            "bearish_marubozu":("up",[bull,bull,bar(105,100,105.1,99.9)]),
            "tweezer_bottom":("down",[bear,bar(103,100,104,98),bar(100,102,102.5,98)]),
            "tweezer_top":("up",[bull,bar(100,103,105,99.5),bar(103,101,105,100.5)]),
            "piercing_line":("down",[bear,bar(103,99,104,98),bar(98.8,102,102.5,98.5)]),
            "dark_cloud_cover":("up",[bull,bar(99,103,104,98),bar(103.2,100,104,99.5)]),
            "morning_star":("down",[bar(103,99,104,98),bar(98.5,98.3,99,98),bar(98.6,102.5,103,98.5)]),
            "evening_star":("up",[bar(99,103,104,98),bar(103.5,103.7,104,103),bar(103.4,99.5,104,99)]),
            "three_white_soldiers":("down",[bar(100,102),bar(101,103),bar(102,104)]),
            "three_black_crows":("up",[bar(104,102),bar(103,101),bar(102,100)]),
            "inverted_hammer":("down",[bear,bear,bar(100,100.2,102.5,99.9)]),
            "shooting_star":("up",[bull,bull,bar(100,100.2,102.5,99.9)]),
            "hanging_man":("up",[bull,bull,bar(100,100.2,100.3,98)]),
            "doji":("down",[bear,bear,bar(100,100.02,102,98)]),
            "dragonfly_doji":("down",[bear,bear,bar(100,100.05,100.1,98)]),
            "gravestone_doji":("up",[bull,bull,bar(100,100.02,102,99.95)]),
            "long_legged_doji":("up",[bull,bull,bar(100,100.02,102,98)]),
            "spinning_top":("up",[bull,bull,bar(100,100.5,102,98)]),
            "inside_bar":("up",[bull,bar(100,102,104,98),bar(100.5,101,103,99)]),
            "outside_bar":("down",[bear,bar(100,101,102,99),bar(100,102,103,98)]),
        }
        for name,(trend,last) in fixtures.items():
            with self.subTest(pattern=name):
                prefix=[bar(120-i,120-i) if trend=="down" else bar(80+i,80+i) for i in range(12)]
                self.assertIn(name,{p["name"] for p in candle_patterns(prefix+last)})
