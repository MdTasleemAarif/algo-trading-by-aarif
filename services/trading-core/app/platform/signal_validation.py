"""Shared, fail-closed signal checks for paper, live planning and model replay."""
from math import isfinite

from app.platform.contracts import DEFAULT_POLICY, TradingError


def finite_number(value):
    if isinstance(value, bool):
        return None
    try:
        result = float(value)
    except (ValueError, TypeError, OverflowError):
        return None
    return result if isfinite(result) else None


def validate_signal(prediction, policy):
    minimum_probability = finite_number(policy.get("signal_probability_threshold", DEFAULT_POLICY["signal_probability_threshold"]))
    minimum_edge = finite_number(policy.get("min_edge_pct", DEFAULT_POLICY["min_edge_pct"]))
    if minimum_probability is None or not .60 <= minimum_probability < 1 or minimum_edge is None or minimum_edge < .15:
        raise TradingError("INVALID_SIGNAL_POLICY")
    prediction = prediction if isinstance(prediction, dict) else {}
    probability = finite_number(prediction.get("probability_net_positive"))
    expected = finite_number(prediction.get("expected_net_return_pct"))
    uncertainty = prediction.get("uncertainty", {"abstain": False})
    valid_uncertainty = isinstance(uncertainty, dict) and isinstance(uncertainty.get("abstain"), bool)
    valid_distribution = isinstance(prediction.get("ood"), bool) and valid_uncertainty
    in_distribution = valid_distribution and not prediction["ood"] and not uncertainty["abstain"]
    valid = probability is not None and 0 <= probability <= 1 and expected is not None and valid_distribution
    checks = [
        {"code":"INVALID_MODEL_OUTPUT", "label":"Complete, finite model outputs", "passed":valid,
         "observed":"Available" if valid else "Missing or invalid", "required":"Available", "unit":""},
        {"code":"MODEL_UNCERTAINTY", "label":"Model distribution and uncertainty", "passed":bool(in_distribution),
         "observed":"Within training range" if in_distribution else "Uncertain or outside training range" if valid_distribution else "Unavailable",
         "required":"Within training range", "unit":""},
        {"code":"PROBABILITY_BELOW_MINIMUM", "label":"Model-estimated probability of positive net return",
         "passed":probability is not None and 0 <= probability <= 1 and probability >= minimum_probability,
         "observed":probability * 100 if probability is not None and 0 <= probability <= 1 else None,
         "required":minimum_probability * 100, "unit":"%", "comparison":">="},
        {"code":"EXPECTED_NET_RETURN_BELOW_MINIMUM", "label":"Model-estimated net return",
         "passed":expected is not None and expected >= minimum_edge,
         "observed":expected, "required":minimum_edge, "unit":"%", "comparison":">="},
    ]
    blockers = [check["code"] for check in checks if not check["passed"]]
    return {"eligible":not blockers, "checks":checks, "blockers":blockers,
            "policy_version":policy.get("version"), "minimum_probability":minimum_probability,
            "minimum_net_return_pct":minimum_edge,
            "summary":"Signal checks passed; execution and risk approval are still required" if not blockers else "Waiting for a qualifying signal"}
