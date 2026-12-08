"""Bounded PAPER portfolio settings; live risk ceilings are independent."""
from app.platform.contracts import TradingError, money

WATCHLIST_PER_VENUE = 10
WATCHLIST_TOTAL = 20
PAPER_MAX_POSITIONS = 2


def validate_watchlist(items):
    if len(items) > WATCHLIST_TOTAL:
        raise TradingError("WATCHLIST_LIMIT_EXCEEDED")
    counts, identities = {}, set()
    from app.platform.research import TIMEFRAMES
    for item in items:
        venue, instrument = item.get("venue"), item.get("instrument_id")
        if set(item)-{"venue","instrument_id","timeframe"} or venue not in {"COINDCX","UPSTOX"} or not isinstance(instrument,str) or not instrument or item.get("timeframe","15m") not in TIMEFRAMES:
            raise TradingError("INVALID_WATCHLIST")
        identity=(venue,instrument)
        if identity in identities:
            raise TradingError("DUPLICATE_WATCHLIST_INSTRUMENT")
        identities.add(identity)
        counts[venue]=counts.get(venue,0)+1
        if counts[venue]>WATCHLIST_PER_VENUE:
            raise TradingError("WATCHLIST_VENUE_LIMIT_EXCEEDED")
    return counts


def paper_limits(tx, policy):
    profile=tx.get("configuration","paper_portfolio",{})
    if not profile.get("enabled"):
        return {"max_positions_venue":policy["max_positions_venue"],"max_positions_total":policy["max_positions_total"],"maximum_open_risk_pct":"0.50"}
    values=[profile.get(k,1) for k in ("max_positions_venue","max_positions_total")]
    if any(not isinstance(value,int) or isinstance(value,bool) or not 1<=value<=PAPER_MAX_POSITIONS for value in values):
        raise TradingError("INVALID_PAPER_PORTFOLIO_LIMITS")
    risk=money(profile.get("maximum_open_risk_pct","0.50"),True)
    if risk>money("0.50"):
        raise TradingError("PAPER_PORTFOLIO_RISK_ENVELOPE_EXCEEDED")
    return {"max_positions_venue":values[0],"max_positions_total":min(values[1],policy["max_positions_total"]),"maximum_open_risk_pct":str(risk)}
