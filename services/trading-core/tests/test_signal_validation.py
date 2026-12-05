import json
import unittest

from app.platform.contracts import DEFAULT_POLICY, TradingError
from app.platform.signal_validation import validate_signal


class SignalValidationTests(unittest.TestCase):
    def signal(self,**changes):
        return {"ood":False,"probability_net_positive":.8,"expected_net_return_pct":.5,**changes}

    def test_exact_thresholds_pass_without_bypassing_other_order_checks(self):
        result=validate_signal(self.signal(probability_net_positive=.6,expected_net_return_pct=.15),DEFAULT_POLICY)
        self.assertTrue(result["eligible"])
        self.assertEqual(result["blockers"],[])
        self.assertIn("risk approval",result["summary"])

    def test_low_probability_and_negative_return_have_separate_explanations(self):
        result=validate_signal(self.signal(probability_net_positive=.45,expected_net_return_pct=-.38),DEFAULT_POLICY)
        self.assertEqual(result["blockers"],["PROBABILITY_BELOW_MINIMUM","EXPECTED_NET_RETURN_BELOW_MINIMUM"])
        self.assertFalse(result["eligible"])
        self.assertEqual(result["checks"][2]["observed"],45)
        self.assertEqual(result["checks"][2]["required"],60)
        self.assertEqual(result["checks"][3]["required"],.15)

    def test_high_probability_cannot_override_negative_net_return(self):
        result=validate_signal(self.signal(expected_net_return_pct=-.01),DEFAULT_POLICY)
        self.assertEqual(result["blockers"],["EXPECTED_NET_RETURN_BELOW_MINIMUM"])

    def test_distribution_rejection_is_independent_of_positive_predictions(self):
        result=validate_signal(self.signal(ood=True),DEFAULT_POLICY)
        self.assertEqual(result["blockers"],["MODEL_UNCERTAINTY"])

    def test_ensemble_abstention_is_respected_even_with_inconsistent_ood_flag(self):
        result=validate_signal(self.signal(uncertainty={"abstain":True}),DEFAULT_POLICY)
        self.assertFalse(result["eligible"])
        self.assertIn("MODEL_UNCERTAINTY",result["blockers"])

    def test_missing_nonfinite_and_out_of_range_predictions_fail_closed(self):
        for key,values in {"probability_net_positive":[None,float('nan'),float('inf'),-.1,1.1,True],"expected_net_return_pct":[None,float('nan'),float('-inf'),False],"ood":[None,0,"false"],"uncertainty":[None,{"abstain":"false"}]}.items():
            for value in values:
                with self.subTest(key=key,value=value):
                    result=validate_signal(self.signal(**{key:value}),DEFAULT_POLICY)
                    self.assertFalse(result["eligible"])
                    self.assertIn("INVALID_MODEL_OUTPUT",result["blockers"])
                    json.dumps(result,allow_nan=False)

    def test_stricter_configured_thresholds_are_used(self):
        result=validate_signal(self.signal(),{**DEFAULT_POLICY,"signal_probability_threshold":"0.9","min_edge_pct":"0.6"})
        self.assertFalse(result["eligible"])
        self.assertEqual(result["minimum_probability"],.9)
        self.assertEqual(result["minimum_net_return_pct"],.6)

    def test_invalid_or_weakened_configuration_is_not_silently_accepted(self):
        for change in ({"signal_probability_threshold":"0.59"},{"signal_probability_threshold":"NaN"},{"signal_probability_threshold":"1"},{"min_edge_pct":"0.14"},{"min_edge_pct":"inf"}):
            with self.subTest(change=change),self.assertRaisesRegex(TradingError,"INVALID_SIGNAL_POLICY"):
                validate_signal(self.signal(),{**DEFAULT_POLICY,**change})

    def test_legacy_policy_uses_existing_default_signal_thresholds(self):
        result=validate_signal(self.signal(),{})
        self.assertTrue(result["eligible"])
        self.assertEqual(result["minimum_probability"],.6)
        self.assertEqual(result["minimum_net_return_pct"],.15)
