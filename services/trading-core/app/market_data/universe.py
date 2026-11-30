from __future__ import annotations

from dataclasses import dataclass
from decimal import Decimal
from typing import Any

from app.adapters.coindcx import CoinDCXAdapter
from app.adapters.upstox import UpstoxAdapter
from app.domain.types import Venue
from app.infra.postgres import PostgresRepository


@dataclass(frozen=True)
class UniverseCandidate:
    instrument_id: str
    score: Decimal
    volume: Decimal
    last_price: Decimal
    spread_pct: Decimal
    stream_pair: str | None = None


class UniverseManager:
    """Discovers and ranks liquid instruments from venue-owned market data.

    It is intentionally deterministic and liquidity-first; ML still decides whether a selected
    instrument becomes a trade. Universe ranking never constitutes a BUY signal by itself.
    """

    def __init__(self, repository: PostgresRepository) -> None:
        self.repository = repository
        self.selected: dict[str, list[UniverseCandidate]] = {"UPSTOX": [], "COINDCX": []}

    async def sync_coindcx(self, adapter: CoinDCXAdapter) -> int:
        return await self.repository.upsert_instruments(await adapter.list_instruments())

    async def sync_upstox(self, adapter: UpstoxAdapter) -> int:
        return await self.repository.upsert_instruments(await adapter.list_instruments())

    async def select_coindcx(self, adapter: CoinDCXAdapter, limit: int = 50) -> list[UniverseCandidate]:
        instruments = await self.repository.active_instruments(Venue.COINDCX.value, 5000)
        by_symbol = {str(i["instrument_id"]): i for i in instruments}
        tickers = await adapter.market_tickers()
        ranked: list[UniverseCandidate] = []
        for t in tickers:
            market = str(t.get("market") or t.get("symbol") or t.get("s") or "")
            row = by_symbol.get(market)
            if row is None:
                continue
            last = Decimal(str(t.get("last_price") or t.get("last") or t.get("close") or 0))
            volume = Decimal(str(t.get("volume") or t.get("vol") or 0))
            bid = Decimal(str(t.get("bid") or 0)); ask = Decimal(str(t.get("ask") or 0))
            if last <= 0 or volume <= 0:
                continue
            spread = Decimal("0")
            if bid > 0 and ask > 0:
                mid = (bid + ask) / Decimal("2")
                spread = ((ask - bid) / mid) * Decimal("100") if mid > 0 else Decimal("999")
            if spread > Decimal("0.75"):
                continue
            turnover = last * volume
            metadata = row.get("metadata") or {}
            if isinstance(metadata, str):
                import json
                metadata = json.loads(metadata)
            pair = str(metadata.get("pair") or metadata.get("ecode") or market)
            ranked.append(UniverseCandidate(market, turnover / (Decimal("1") + spread), volume, last, spread, pair))
        ranked.sort(key=lambda x: x.score, reverse=True)
        self.selected["COINDCX"] = ranked[:limit]
        return self.selected["COINDCX"]

    async def select_upstox(self, adapter: UpstoxAdapter, limit: int = 100, scan_limit: int = 4000) -> list[UniverseCandidate]:
        instruments = await self.repository.active_instruments(Venue.UPSTOX.value, scan_limit)
        ranked: list[UniverseCandidate] = []
        for start in range(0, len(instruments), 500):
            batch = instruments[start:start + 500]
            quotes = await adapter.full_quotes([str(i["instrument_id"]) for i in batch])
            # V3 data keys may be exchange:symbol rather than instrument_key, so match by
            # explicit instrument_token first, then by normalized key when available.
            by_token: dict[str, dict[str, Any]] = {}
            for value in quotes.values():
                if isinstance(value, dict) and value.get("instrument_token"):
                    by_token[str(value["instrument_token"])] = value
            for row in batch:
                iid = str(row["instrument_id"])
                q = by_token.get(iid)
                if q is None:
                    symbol = str(row.get("symbol") or "")
                    q = quotes.get(f"NSE_EQ:{symbol}") if isinstance(quotes, dict) else None
                if not isinstance(q, dict):
                    continue
                last = Decimal(str(q.get("last_price") or 0)); volume = Decimal(str(q.get("volume") or 0))
                if last <= 0 or volume <= 0:
                    continue
                depth = q.get("depth") or {}
                buys = depth.get("buy") or []; sells = depth.get("sell") or []
                bid = Decimal(str(buys[0].get("price", 0))) if buys else Decimal("0")
                ask = Decimal(str(sells[0].get("price", 0))) if sells else Decimal("0")
                spread = Decimal("0")
                if bid > 0 and ask > 0:
                    mid = (bid + ask) / Decimal("2")
                    spread = ((ask - bid) / mid) * Decimal("100") if mid > 0 else Decimal("999")
                if spread > Decimal("0.75"):
                    continue
                turnover = last * volume
                ranked.append(UniverseCandidate(iid, turnover / (Decimal("1") + spread), volume, last, spread))
        ranked.sort(key=lambda x: x.score, reverse=True)
        self.selected["UPSTOX"] = ranked[:limit]
        return self.selected["UPSTOX"]
