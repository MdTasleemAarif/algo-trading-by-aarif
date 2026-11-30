from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from urllib.parse import urlparse

from app.platform.contracts import TradingError, aware
from app.platform.store import Store, now

POSITIVE = {"growth", "profit", "approval", "expansion", "upgrade", "record"}
NEGATIVE = {"fraud", "loss", "breach", "hack", "default", "penalty", "downgrade"}


def ingest_news(store: Store, item: dict, actor: str) -> dict:
    if len(item["text"]) > 20000 or len(item["title"]) > 300:
        raise TradingError("NEWS_SIZE_LIMIT")
    url = urlparse(item["url"])
    if url.scheme != "https" or not url.hostname or url.username or url.password:
        raise TradingError("HTTPS_SOURCE_REQUIRED")
    published = aware(item["published_at"])
    first_seen = datetime.now(timezone.utc)
    if published > first_seen:
        raise TradingError("FUTURE_NEWS")
    text = item["text"]
    words = set(re.findall(r"[a-z]+", text.lower()))
    score = len(words & POSITIVE) - len(words & NEGATIVE)
    category = "security" if words & {"breach", "hack"} else "earnings" if words & {"earnings", "profit", "loss"} else "other"
    # Text is NEVER executed or passed to tools. This optional baseline does not
    # claim an LLM's interpretation is a calibrated trading probability.
    record = {"id": hashlib.sha256((item["title"].strip().lower() + text.strip().lower()).encode()).hexdigest(), "title": item["title"], "text": text, "url": item["url"], "entities": item.get("entities", []), "published_at": published.isoformat(), "first_seen_at": first_seen.isoformat(), "category": category, "sentiment": "positive" if score > 0 else "negative" if score < 0 else "neutral", "classifier": "unvalidated-keyword-baseline", "used_for_live_trading": False, "trust": "USER_SUPPLIED_UNVERIFIED", "source_instructions_ignored": True}
    with store.transaction() as tx:
        existing = tx.get("news", record["id"])
        if existing:
            return existing
        tx.put("news", record["id"], record)
        tx.event(actor, "NEWS_INGESTED", {"id": record["id"], "url": record["url"], "first_seen_at": record["first_seen_at"]})
    return record
