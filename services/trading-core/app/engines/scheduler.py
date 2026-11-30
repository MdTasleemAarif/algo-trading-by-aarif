from __future__ import annotations

from datetime import date, datetime, time
from zoneinfo import ZoneInfo

from app.domain.market import MarketState
from app.domain.types import Venue


IST = ZoneInfo("Asia/Kolkata")


class MarketScheduler:
    """Fail-closed session gate.

    Holiday/special-session dates can be injected from an official source. Weekday hours here are
    ordinary NSE cash-market controls, not a permanent exchange calendar.
    """

    def __init__(self, nse_holidays: set[date] | None = None) -> None:
        self.nse_holidays = nse_holidays or set()

    def state(self, venue: Venue, now: datetime | None = None) -> MarketState:
        if venue in {Venue.COINDCX, Venue.MOCK}:
            return MarketState.ACTIVE_24_7
        current = (now or datetime.now(IST)).astimezone(IST)
        if current.weekday() >= 5 or current.date() in self.nse_holidays:
            return MarketState.CLOSED
        t = current.time().replace(tzinfo=None)
        if time(9, 0) <= t < time(9, 15):
            return MarketState.PRE_OPEN
        if time(9, 15) <= t < time(9, 25):
            return MarketState.OPEN  # observation period; entry policy can remain disabled
        if time(9, 25) <= t < time(15, 0):
            return MarketState.OPEN
        if time(15, 0) <= t < time(15, 10):
            return MarketState.ENTRY_CUTOFF
        if time(15, 10) <= t < time(15, 20):
            return MarketState.EXIT_ONLY
        return MarketState.CLOSED

    def can_open_new_position(self, venue: Venue, now: datetime | None = None) -> bool:
        if venue in {Venue.COINDCX, Venue.MOCK}:
            return True
        current = (now or datetime.now(IST)).astimezone(IST)
        # Explicitly keep the first ten minutes as observation-only.
        return self.state(venue, current) == MarketState.OPEN and current.time().replace(tzinfo=None) >= time(9, 25)

    def should_force_exit(self, venue: Venue, now: datetime | None = None) -> bool:
        return venue == Venue.UPSTOX and self.state(venue, now) == MarketState.EXIT_ONLY

    @classmethod
    def is_venue_open(cls, venue: Venue, now: datetime | None = None) -> bool:
        return cls().can_open_new_position(venue, now)
