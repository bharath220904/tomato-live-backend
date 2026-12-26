import json
import math
import time
from .geo import distance_km

def snapshot(c, order, settings, now=None):
    now = time.time() if now is None else now
    o = dict(order)
    rider = c.execute("SELECT * FROM actors WHERE id=?", (o["rider_id"],)).fetchone() if o["rider_id"] else None
    loc, eta, online = None, None, False
    if rider and rider["last_ping"] is not None:
        online = rider["last_ping"] > now - settings.offline_seconds
        loc = {"lat": rider["lat"], "lng": rider["lng"], "timestamp": rider["last_ping"], "online": online}
        if online and o["status"] not in {"DELIVERED","CANCELLED"}:
            if o["status"] == "PICKED_UP":
                distance = distance_km(rider["lat"],rider["lng"],o["dropoff_lat"],o["dropoff_lng"])
            else:
                distance = distance_km(rider["lat"],rider["lng"],o["pickup_lat"],o["pickup_lng"]) + distance_km(o["pickup_lat"],o["pickup_lng"],o["dropoff_lat"],o["dropoff_lng"])
            eta = math.ceil(distance * 1.25 / settings.eta_speed * 3600)
    if o["status"] == "DELIVERED": eta = 0
    return {
        "id": o["id"], "order_id": o["id"], "status": o["status"], "total": float(o["total"]),
        "paid": bool(o["paid"]), "payment_status": "SUCCEEDED" if o["paid"] else "PENDING",
        "customer_id": o["customer_id"], "restaurant_id": o["restaurant_id"], "rider_id": o["rider_id"],
        "pickup": {"lat": o["pickup_lat"], "lng": o["pickup_lng"]},
        "dropoff": {"lat": o["dropoff_lat"], "lng": o["dropoff_lng"]},
        "items": json.loads(o["items_json"]), "rider_location": loc, "location": loc,
        "rider_online": online, "eta_seconds": eta, "eta_minutes": None if eta is None else round(eta/60,2),
        "created_at": o["created_at"], "updated_at": o["updated_at"], "ready_at": o["ready_at"],
    }

def emit(c, order_id, kind, settings, now):
    o = c.execute("SELECT * FROM orders WHERE id=?", (order_id,)).fetchone()
    payload = snapshot(c,o,settings,now)
    event = {**payload, "type": kind}
    c.execute("INSERT INTO tracking_events(order_id,kind,payload,created_at) VALUES(?,?,?,?)",
              (order_id,kind,json.dumps(event,separators=(",",":")),now))
    return payload
