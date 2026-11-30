import sys
from pathlib import Path
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.domain.market import Candle, Tick
from app.domain.types import Venue
from app.market_data.candles import CandleBuilder
from app.market_data.features import compute_features


class CandleFeatureTests(unittest.TestCase):
    def test_builder_rolls_candle(self):
        b = CandleBuilder(("1m",))
        t0 = datetime(2026, 1, 1, 0, 0, 1, tzinfo=timezone.utc)
        self.assertEqual(b.update(Tick(Venue.COINDCX, "BTCUSDT", Decimal("100"), Decimal("1"), exchange_ts=t0)), [])
        self.assertEqual(b.update(Tick(Venue.COINDCX, "BTCUSDT", Decimal("102"), Decimal("2"), exchange_ts=t0 + timedelta(seconds=30))), [])
        out = b.update(Tick(Venue.COINDCX, "BTCUSDT", Decimal("101"), Decimal("1"), exchange_ts=t0 + timedelta(seconds=61)))
        self.assertEqual(len(out), 1)
        self.assertEqual(out[0].open, Decimal("100"))
        self.assertEqual(out[0].high, Decimal("102"))
        self.assertEqual(out[0].close, Decimal("102"))
        self.assertEqual(out[0].volume, Decimal("3"))

    def test_feature_engine(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        candles = []
        for i in range(30):
            p = Decimal("100") + Decimal(i)
            candles.append(Candle(Venue.COINDCX, "BTCUSDT", "1m", base + timedelta(minutes=i), p, p + 1, p - 1, p + Decimal("0.5"), Decimal(100 + i)))
        fv = compute_features(candles)
        self.assertIn("trend", fv.values)
        self.assertGreater(fv.values["relative_volume"], 1.0)
        self.assertIn("bullish_engulfing", fv.values)
        self.assertIn("hammer", fv.values)
        self.assertTrue(all(0.0 <= fv.values[name] <= 1.0 for name in ("body_to_range", "upper_wick_to_range", "lower_wick_to_range")))
        self.assertEqual(fv.feature_version, "features-1.1")

    def test_explainable_candle_patterns(self):
        base = datetime(2026, 1, 1, tzinfo=timezone.utc)
        candles = []
        for i in range(18):
            p = Decimal("100") + Decimal(i) / 10
            candles.append(Candle(Venue.COINDCX, "BTCINR", "1m", base + timedelta(minutes=i), p, p + 1, p - 1, p + Decimal("0.2"), Decimal("100")))
        candles.append(Candle(Venue.COINDCX, "BTCINR", "1m", base + timedelta(minutes=18), Decimal("102"), Decimal("102.2"), Decimal("100.8"), Decimal("101"), Decimal("100")))
        candles.append(Candle(Venue.COINDCX, "BTCINR", "1m", base + timedelta(minutes=19), Decimal("100.8"), Decimal("102.5"), Decimal("100.7"), Decimal("102.2"), Decimal("120")))
        values = compute_features(candles).values
        self.assertEqual(values["bullish_engulfing"], 1.0)
        self.assertEqual(values["bearish_engulfing"], 0.0)


if __name__ == "__main__":
    unittest.main()
