#!/usr/bin/env python3
"""Restore a SQLite backup to a NEW offline path, with integrity verification."""
from __future__ import annotations
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import sqlite3
import sys
import tempfile
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/"services/trading-core"))
from app.platform.store import Store, canonical, now

parser = argparse.ArgumentParser()
parser.add_argument("--source", required=True)
parser.add_argument("--target", required=True)
parser.add_argument("--encrypted",action="store_true")
args = parser.parse_args()
source, target = Path(args.source).resolve(), Path(args.target).resolve()
if not source.is_file() or target.exists() or source == target:
    parser.error("Source must be a file and target must be a new, distinct offline path")
with tempfile.TemporaryDirectory(prefix="arixa-restore-") as temp:
    if args.encrypted:
        from app.platform.vault import decrypt
        decoded=Path(temp)/"decoded.db"
        decoded.write_bytes(decrypt(source.read_text(),"BACKUP_ENCRYPTION_KEY"))
        os.chmod(decoded,0o600)
        source=decoded
    conn = sqlite3.connect(f"file:{source}?mode=ro", uri=True)
    try:
        if conn.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            parser.error("Source database integrity check failed")
        rows = [json.loads(row[0]) for row in conn.execute("SELECT body FROM platform_records WHERE collection='audit' ORDER BY record_key").fetchall()]
        head_row = conn.execute("SELECT body FROM platform_records WHERE collection='meta' AND record_key='audit'").fetchone()
        previous, sequence = "0" * 64, 0
        for item in rows:
            original = dict(item)
            digest = original.pop("hash", "")
            sequence += 1
            if item.get("seq") != sequence or item.get("previous_hash") != previous or hashlib.sha256(canonical(original).encode()).hexdigest() != digest:
                parser.error("Source audit integrity failed")
            previous = digest
        head = json.loads(head_row[0]) if head_row else {"seq": 0, "hash": "0" * 64}
        if head != {"seq": sequence, "hash": previous}:
            parser.error("Source audit integrity failed")
    finally:
        conn.close()
    target.parent.mkdir(parents=True, exist_ok=True)
    with open(target,"xb") as output,open(source,"rb") as input_stream:
        os.chmod(target,0o600)
        shutil.copyfileobj(input_stream,output)
restored=Store(str(target))
with restored.transaction() as tx:
    for activation in tx.all("live_activations"):
        activation["enabled"]=False
        tx.put("live_activations",activation["venue"],activation)
    for venue in ("UPSTOX","COINDCX"):
        tx.put("live_locks",venue,{"latched":True,"reason":"OFFLINE_BACKUP_RESTORE","ts":now()})
    tx.put("controls","GLOBAL",{"scope":"GLOBAL","state":"RISK_LOCKED","latched":True,"reason":"RESTORE_REQUIRES_RECONCILIATION","ts":now()})
    tx.sql("DELETE FROM platform_records WHERE collection='sessions'")
    tx.event("local-operator","OFFLINE_RESTORE_LIVE_LOCKED",{})
print("Restored to a new offline path. Run audit integrity and ledger reconciliation before use; no live state was rearmed.")
