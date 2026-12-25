import hashlib
import json
import time
from .dispatch import enqueue
from .errors import err
from .security import new_id
from .tracking import snapshot, emit

def get_order(c, order_id):
    o = c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    if not o: err(404,"ORDER_NOT_FOUND","Order not found.")
    return o

def authorize_order(actor, o):
    if actor["role"] == "admin": return
    keys = {"customer":"customer_id","restaurant":"restaurant_id","rider":"rider_id"}
    if o[keys[actor["role"]]] != actor["id"]:
        err(403,"FORBIDDEN","Order belongs to another actor.")

def create_order(db,settings,actor,body,key):
    payload = body.model_dump(mode="json")
    payload["total"] = str(body.total.normalize())
    digest = hashlib.sha256(json.dumps(payload,sort_keys=True,separators=(",",":")).encode()).hexdigest()
    with db.write() as c:
        now = time.time()
        prior = c.execute("SELECT * FROM orders WHERE customer_id=? AND idem_key=?",(actor["id"],key)).fetchone()
        if prior:
            if prior["request_hash"] != digest:
                err(409,"IDEMPOTENCY_CONFLICT","Idempotency key was already used with different data.")
            return snapshot(c,prior,settings,now),False
        restaurant = c.execute("SELECT * FROM actors WHERE id=? AND role='restaurant'",(body.restaurant_id,)).fetchone()
        if not restaurant: err(404,"RESTAURANT_NOT_FOUND","Restaurant not found.")
        pickup = (body.pickup.lat,body.pickup.lng) if body.pickup else (restaurant["lat"],restaurant["lng"])
        dropoff = (body.dropoff.lat,body.dropoff.lng) if body.dropoff else (actor["lat"],actor["lng"])
        if None in pickup or None in dropoff:
            err(422,"MISSING_LOCATION","Pickup and dropoff coordinates are required.")
        oid = new_id()
        c.execute("""INSERT INTO orders(id,customer_id,restaurant_id,status,total,pickup_lat,pickup_lng,dropoff_lat,dropoff_lng,items_json,idem_key,request_hash,created_at,updated_at)
            VALUES(?,?,?,'PLACED',?,?,?,?,?,?,?,?,?,?)""",(oid,actor["id"],body.restaurant_id,str(body.total),*pickup,*dropoff,json.dumps(body.items),key,digest,now,now))
        emit(c,oid,"status",settings,now)
        return snapshot(c,get_order(c,oid),settings,now),True

NEXT = {"PLACED":"ACCEPTED","ACCEPTED":"READY","READY":"PICKED_UP","PICKED_UP":"DELIVERED"}
ROLE = {"ACCEPTED":"restaurant","READY":"restaurant","PICKED_UP":"rider","DELIVERED":"rider"}

def set_status(db,settings,actor,order_id,target):
    with db.write() as c:
        now = time.time()
        o = get_order(c,order_id)
        authorize_order(actor,o)
        if target == "CANCELLED":
            allowed = (actor["role"] in {"admin","restaurant"} and o["status"] in {"PLACED","ACCEPTED","READY"}) or (actor["role"]=="customer" and o["status"] in {"PLACED","ACCEPTED"})
            if not allowed: err(409,"ILLEGAL_TRANSITION","Cancellation is not allowed at this stage or by this role.")
        else:
            if actor["role"] != "admin" and actor["role"] != ROLE.get(target):
                err(403,"FORBIDDEN","Role cannot set this status.")
            if NEXT.get(o["status"]) != target:
                err(409,"ILLEGAL_TRANSITION",f"Cannot change {o['status']} to {target}.")
            if target == "ACCEPTED" and not o["paid"]:
                err(409,"PAYMENT_REQUIRED","Payment must succeed before acceptance.")
            if target in {"PICKED_UP","DELIVERED"} and not o["rider_id"]:
                err(409,"RIDER_REQUIRED","Order must have an assigned rider.")
        c.execute("UPDATE orders SET status=?,updated_at=?,ready_at=CASE WHEN ?='READY' THEN ? ELSE ready_at END WHERE id=?",
                  (target,now,target,now,order_id))
        if target == "READY": enqueue(c,order_id,now)
        elif target == "CANCELLED":
            c.execute("UPDATE offers SET state='CANCELLED' WHERE order_id=? AND state='PENDING'",(order_id,))
            c.execute("DELETE FROM dispatch_jobs WHERE order_id=?",(order_id,))
        emit(c,order_id,"status",settings,now)
        return snapshot(c,get_order(c,order_id),settings,now)
