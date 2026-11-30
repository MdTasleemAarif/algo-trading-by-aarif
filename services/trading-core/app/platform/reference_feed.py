"""Optional authenticated normalized reference/statement provider, off by default."""
from datetime import datetime,timezone
import os
import httpx
from app.platform.contracts import aware
from app.platform.news_pipeline import endpoint,bounded_json
from app.platform.store import now


async def poll_reference(platform,client=None):
    if os.getenv("REFERENCE_FEED_ENABLED","false").lower()!="true":return {"enabled":False}
    store=platform.store
    old=store.read("worker_status","reference",{})
    if old.get("ts") and (datetime.now(timezone.utc)-aware(old["ts"])).total_seconds()<300:return old
    own=client is None;client=client or httpx.AsyncClient(timeout=10,follow_redirects=False,trust_env=False)
    try:
        from app.platform.advanced_api import ReferenceBatch,apply_reference_batch
        url=endpoint(os.getenv("REFERENCE_FEED_URL",""),set(os.getenv("REFERENCE_ALLOWED_HOSTS","").split(",")))
        payload=await bounded_json(client,"GET",url,headers={"Authorization":"Bearer "+os.getenv("REFERENCE_API_KEY","")})
        # Credentials are NOT accepted from the provider's JSON.
        if "password" in payload or "otp" in payload:raise ValueError("Provider credentials field rejected")
        validated=ReferenceBatch.model_validate({**payload,"password":"SERVER_CONFIGURED_PROVIDER"})
        results=apply_reference_batch(store,validated.model_dump(mode="json"),"configured-reference-provider")
        from app.platform.asset_accounting import resolve_charges
        from app.platform.reference import apply_due_actions
        results.update(charges=resolve_charges(store),actions=apply_due_actions(platform))
        row={"enabled":True,"healthy":results["all_succeeded"],"ts":now(),"results":results}
    except Exception as exc:row={"enabled":True,"healthy":False,"ts":now(),"error":getattr(exc,"code",type(exc).__name__)}
    finally:
        if own:await client.aclose()
    with store.transaction() as tx:tx.put("worker_status","reference",row)
    return row
