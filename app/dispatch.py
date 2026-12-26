"""Durable, database-backed queue. HTTP handlers only enqueue work."""
import asyncio
import logging
import time
from .errors import err
from .geo import nearby
from .security import new_id
from .tracking import emit, snapshot

log = logging.getLogger(__name__)

def enqueue(c, order_id, due):
    c.execute("INSERT INTO dispatch_jobs(order_id,due_at) VALUES(?,?) ON CONFLICT(order_id) DO UPDATE SET due_at=excluded.due_at", (order_id,due))

def jobs_due(db, now, limit=100):
    with db.read() as c:
        return [r[0] for r in c.execute("SELECT order_id FROM dispatch_jobs WHERE due_at<=? ORDER BY due_at LIMIT ?", (now,limit))]

def load(c, rider_id, now):
    active = c.execute("SELECT COUNT(*) FROM orders WHERE rider_id=? AND status IN ('READY','PICKED_UP')", (rider_id,)).fetchone()[0]
    reserved = c.execute("SELECT COUNT(*) FROM offers WHERE rider_id=? AND state='PENDING' AND expires_at>?", (rider_id,now)).fetchone()[0]
    return active,reserved

def dispatch_one(db, settings, order_id):
    with db.write() as c:
        _dispatch_one(c, settings, order_id)

def _dispatch_one(c, settings, order_id):
    now = time.time()
    job = c.execute("SELECT * FROM dispatch_jobs WHERE order_id=?", (order_id,)).fetchone()
    if not job or job["due_at"] > now:
        return
    o = c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not o or o["status"] != "READY" or o["rider_id"]:
        c.execute("DELETE FROM dispatch_jobs WHERE order_id=?", (order_id,))
        return
    c.execute("UPDATE offers SET state='EXPIRED' WHERE order_id=? AND state='PENDING' AND expires_at<=?", (order_id,now))
    pending = c.execute("SELECT * FROM offers WHERE order_id=? AND state='PENDING'", (order_id,)).fetchone()
    if pending:
        enqueue(c,order_id,pending["expires_at"])
        return
    # Try unoffered riders before retrying a previous rider after a cooldown.
    tried = {r["rider_id"]: r["latest"] for r in c.execute(
        "SELECT rider_id, MAX(created_at) AS latest FROM offers WHERE order_id=? GROUP BY rider_id", (order_id,))}
    candidates = nearby(c,o["pickup_lat"],o["pickup_lng"],settings.radius_km,now,settings.offline_seconds,available_only=True)
    # Candidates are already distance-sorted. One pass for new riders, then
    # cooldown retries; stop at the first capacity slot rather than scanning all.
    rider_id = None
    for previously_tried in (False, True):
        for _,r in candidates:
            rid = r["id"]
            if (rid in tried) != previously_tried:
                continue
            if previously_tried and tried[rid] > now-max(60,settings.offer_ttl*2):
                continue
            # nearby() already filtered capacity inside this transaction.
            rider_id = rid
            break
        if rider_id is not None:
            break
    if rider_id is None:
        enqueue(c,order_id,now+2)
        return
    expiry = now + settings.offer_ttl
    c.execute("INSERT INTO offers VALUES(?,?,?,?,?,?)",(new_id(),order_id,rider_id,"PENDING",now,expiry))
    enqueue(c,order_id,expiry)

def dispatch_batch(db, settings, ids):
    # Small batches reduce commit and scheduling overhead. Every reservation
    # from an earlier job is visible to the next job in the same transaction.
    with db.write() as c:
        for order_id in ids:
            _dispatch_one(c, settings, order_id)

async def worker(db, settings, stop):
    while not stop.is_set():
        try:
            ids = await asyncio.to_thread(jobs_due,db,time.time())
            for offset in range(0,len(ids),8):
                if stop.is_set(): return
                await asyncio.to_thread(dispatch_batch,db,settings,ids[offset:offset+8])
            await asyncio.sleep(0 if len(ids)==100 else settings.poll_seconds)
        except asyncio.CancelledError:
            raise
        except Exception:
            log.exception("Dispatch iteration failed; durable jobs will be retried")
            await asyncio.sleep(1)

def accept_offer(db, settings, rider_id, offer_id):
    with db.write() as c:
        now = time.time()
        offer = c.execute("SELECT * FROM offers WHERE id=? AND rider_id=?", (offer_id,rider_id)).fetchone()
        if not offer: err(404,"OFFER_NOT_FOUND","Offer not found.")
        order = c.execute("SELECT * FROM orders WHERE id=?", (offer["order_id"],)).fetchone()
        if offer["state"] == "ACCEPTED" and order["rider_id"] == rider_id:
            return snapshot(c,order,settings,now)
        if offer["state"] != "PENDING" or offer["expires_at"] <= now:
            err(409,"OFFER_EXPIRED","Offer is no longer available.")
        if order["status"] != "READY" or order["rider_id"] is not None:
            err(409,"ORDER_UNAVAILABLE","Order is no longer available.")
        rider = c.execute("SELECT * FROM actors WHERE id=? AND role='rider'",(rider_id,)).fetchone()
        if not rider or rider["last_ping"] is None or rider["last_ping"] <= now-settings.offline_seconds:
            err(409,"RIDER_OFFLINE","Send a location ping before accepting.")
        active,reserved = load(c,rider_id,now)
        if active >= rider["capacity"] or active+reserved > rider["capacity"]:
            err(409,"CAPACITY_EXCEEDED","Rider capacity has been reached.")
        # All reads/checks above and mutations here share the same writer lock.
        changed = c.execute("UPDATE orders SET rider_id=?,assigned_at=?,updated_at=? WHERE id=? AND status='READY' AND rider_id IS NULL",
                            (rider_id,now,now,order["id"])).rowcount
        if changed != 1: err(409,"ORDER_UNAVAILABLE","Order was already assigned.")
        c.execute("UPDATE offers SET state='ACCEPTED' WHERE id=?",(offer_id,))
        c.execute("DELETE FROM dispatch_jobs WHERE order_id=?",(order["id"],))
        return emit(c,order["id"],"assigned",settings,now)
