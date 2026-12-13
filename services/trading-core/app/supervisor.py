"""Run separately: python -m app.supervisor --venue UPSTOX [--once]."""
import argparse
import asyncio
import json
import os
import signal
from app.platform.broker_protocol import VenueBrokerPort
from app.platform.engine import TradingPlatform
from app.platform.protection import ProtectionSupervisor
from app.platform.store import Store
from app.platform.venues import VenueService


async def run(venue, once):
    from app.platform.configuration import require_runtime_configuration
    require_runtime_configuration()
    store = Store(os.getenv("PLATFORM_DB_PATH","data/platform.db"),os.getenv("DATABASE_URL",""))
    platform = TradingPlatform(store,os.getenv("TRADING_MODE","PAPER"))
    if platform.mode.value not in {"LIVE","LIVE_CANARY"} or not store.postgres:
        raise SystemExit("Live supervisor requires explicit LIVE_CANARY/LIVE mode and PostgreSQL")
    venue_service=VenueService(platform)
    port = VenueBrokerPort(venue_service.adapter(venue),store)
    supervisor = ProtectionSupervisor(platform,port)
    from app.platform.upstox_auth import UpstoxAuthRenewal
    renewal=UpstoxAuthRenewal(platform)
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT,signal.SIGTERM):
        loop.add_signal_handler(sig,stop.set)
    try:
        if venue=='UPSTOX':await renewal.start()
        while not stop.is_set():
            try:
                print(json.dumps(await supervisor.run_once()),flush=True)
                from app.platform.operations import operations_once
                try:
                    await operations_once(platform)
                except Exception as exc:
                    print(json.dumps({"venue":venue,"operations_error":getattr(exc,"code",type(exc).__name__)}),flush=True)
                # Independent price/calendar recovery continues if the web or
                # prediction service is stopped. Fill/protection work runs first.
                jobs=[j for j in store.list("live_jobs") if j["venue"]==venue and j["state"] not in {"CLOSED","ABORTED"}]
                if venue=="UPSTOX":
                    await venue_service.calendar("live-supervisor")
                for instrument in sorted({j["instrument_id"] for j in jobs})[:10]:
                    try:
                        await venue_service.quote(venue,instrument)
                    except Exception:
                        supervisor.lock("LIVE_PRICE_RECOVERY_FAILED")
            except Exception as exc:
                print(json.dumps({"venue":venue,"error":getattr(exc,"code",type(exc).__name__)}),flush=True)
            if once:
                break
            try:
                await asyncio.wait_for(stop.wait(),timeout=1)
            except asyncio.TimeoutError:
                pass
    finally:
        await renewal.stop()
        supervisor.leadership.release()
        await port.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--venue",choices=["UPSTOX","COINDCX"],required=True)
    parser.add_argument("--once",action="store_true")
    args = parser.parse_args()
    asyncio.run(run(args.venue,args.once))
