"""Database-clock active/passive leadership with monotonically increasing fences."""
from datetime import datetime,timedelta,timezone
from uuid import uuid4
from app.platform.contracts import TradingError,aware


def database_time(tx):
    if tx.postgres:
        return tx.sql("SELECT clock_timestamp()").fetchone()[0].astimezone(timezone.utc)
    value=tx.sql("SELECT strftime('%Y-%m-%dT%H:%M:%f+00:00','now')").fetchone()[0]
    return aware(value)


class ServiceLease:
    def __init__(self,store,name,owner=None,ttl_seconds=30):
        self.store,self.name,self.owner=store,name,owner or uuid4().hex
        self.ttl=max(5,min(120,ttl_seconds));self.epoch=None

    def acquire(self):
        with self.store.transaction() as tx:
            current=database_time(tx)
            old=tx.get("service_leases",self.name,{})
            active=bool(old.get("expires_at") and aware(old["expires_at"])>current)
            if active and old.get("owner")!=self.owner:
                raise TradingError("SERVICE_LEASE_HELD")
            # Even the same process must receive a new fence after expiry.
            epoch=old.get("epoch",0)+(not active or old.get("owner")!=self.owner)
            row={"name":self.name,"owner":self.owner,"epoch":epoch,"renewed_at":current.isoformat(),"expires_at":(current+timedelta(seconds=self.ttl)).isoformat(),"clock":"DATABASE"}
            tx.put("service_leases",self.name,row)
            self.epoch=epoch
            return row

    def valid(self):
        with self.store.transaction(False) as tx:
            current=database_time(tx);row=tx.get("service_leases",self.name,{})
            return row.get("owner")==self.owner and row.get("epoch")==self.epoch and bool(row.get("expires_at") and aware(row["expires_at"])>current)

    def renew(self, epoch):
        """Extend only a still-active fence; never revive or acquire ownership."""
        with self.store.transaction() as tx:
            current=database_time(tx)
            row=tx.get("service_leases",self.name,{})
            if epoch is None or (row.get("owner"),row.get("epoch"))!=(self.owner,epoch) or not row.get("expires_at") or aware(row["expires_at"])<=current:
                raise TradingError("SERVICE_LEASE_LOST")
            row.update(renewed_at=current.isoformat(),expires_at=(current+timedelta(seconds=self.ttl)).isoformat())
            tx.put("service_leases",self.name,row)
            return row

    def release(self):
        with self.store.transaction() as tx:
            row=tx.get("service_leases",self.name,{})
            if row.get("owner")==self.owner and row.get("epoch")==self.epoch:
                row["expires_at"]=database_time(tx).isoformat()
                tx.put("service_leases",self.name,row)


def health(store):
    with store.transaction(False) as tx:
        current=database_time(tx)
        return [{**r,"active":aware(r["expires_at"])>current,"seconds_remaining":max(0,(aware(r["expires_at"])-current).total_seconds())} for r in tx.all("service_leases")]
