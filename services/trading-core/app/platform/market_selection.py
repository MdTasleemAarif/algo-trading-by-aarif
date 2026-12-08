"""Observable market-quality screens, never a promise of future profit."""
from datetime import datetime,timezone
from decimal import Decimal
from app.platform.contracts import TradingError,money

# A bounded, inspectable research universe. Unknown listings and stablecoin pairs
# do not enter simply because their last price or reported volume looks large.
CORE_CRYPTO=("BTC","ETH","SOL","BNB","XRP","ADA","LINK","AVAX","LTC","DOT","BCH","NEAR","ATOM","UNI","AAVE","XLM","TRX","ICP","SUI","ETC")
CORE_EQUITIES=("RELIANCE","TCS","HDFCBANK","ICICIBANK","INFY","BHARTIARTL","ITC","LT","SBIN","HINDUNILVR","BAJFINANCE","AXISBANK","KOTAKBANK","HCLTECH","NTPC","ONGC","POWERGRID","TATAMOTORS","TATASTEEL","JSWSTEEL","WIPRO","TECHM","COALINDIA","BEL","IOC","BPCL","GAIL","PFC","RECLTD","CANBK","BANKBARODA","PNB","UNIONBANK","SAIL","NMDC","NHPC","SJVN","IRFC","BHEL","IDFCFIRSTB","FEDERALBNK","ASHOKLEY","HINDALCO","VEDL","TATAPOWER","INDUSTOWER","DLF","JIOFIN","SBICARD","MOTHERSON")


def book_quality(book, policy, enforce_spread=True):
    bids,asks=book.get("bids",{}),book.get("asks",{})
    if not bids or not asks:raise TradingError("EXECUTABLE_BOOK_REQUIRED")
    bid,ask=max(map(Decimal,bids)),min(map(Decimal,asks))
    stamp=book.get("timestamp") or book.get("ts")
    if not stamp:raise TradingError("QUOTE_TIMESTAMP_REQUIRED")
    age=datetime.now(timezone.utc).timestamp()-float(stamp)/1000
    if not -2<=age<=min(60,policy["max_quote_age_seconds"]):raise TradingError("STALE_QUOTE")
    if not 0<bid<=ask:raise TradingError("INVALID_BOOK")
    spread=(ask/bid-1)*100
    if enforce_spread and spread>money(policy["max_spread_pct"]):raise TradingError("SPREAD_TOO_WIDE")
    bid_depth=sum((Decimal(p)*money(q) for p,q in bids.items() if Decimal(p)>=bid*Decimal("0.995")),Decimal(0))
    ask_depth=sum((Decimal(p)*money(q) for p,q in asks.items() if Decimal(p)<=ask*Decimal("1.005")),Decimal(0))
    top_quantity=min(money(next(q for p,q in bids.items() if Decimal(p)==bid)),money(next(q for p,q in asks.items() if Decimal(p)==ask)))
    return {"bid":bid,"ask":ask,"spread_pct":spread,"depth_inr":min(bid_depth,ask_depth),"top_quantity":top_quantity,"checked_at":datetime.now(timezone.utc).isoformat()}


def minimum_trade(info, price):
    notional=money(info.min_notional or info.metadata.get("min_notional") or 1)
    return max(notional,price*money(info.min_qty or 1))
