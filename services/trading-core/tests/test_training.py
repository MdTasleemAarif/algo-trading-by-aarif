import sys
from pathlib import Path
import tempfile
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.training.pipeline import WalkForwardTrainer


class TrainingTests(unittest.TestCase):
    def test_chronological_training_produces_artifacts(self):
        rows = []
        for i in range(260):
            x = (i % 20 - 10) / 10.0
            rows.append({"features": {"momentum": x, "trend": x * 0.5}, "future_net_return_pct": 0.3 if x > 0 else -0.2})
        with tempfile.TemporaryDirectory() as d:
            result = WalkForwardTrainer(d).train(rows, ["momentum", "trend"], "COINDCX")
            self.assertTrue(Path(result.classifier_path).exists())
            self.assertTrue(Path(result.return_model_path).exists())
            self.assertIn("brier", result.metrics)


if __name__ == "__main__":
    unittest.main()
