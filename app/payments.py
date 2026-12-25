import hashlib
import hmac
import time
from decimal import Decimal
from pydantic import ValidationError
from .errors import err
from .models import PaymentEvent
from .orders import get_order
from .tracking import emit

def process_payment(db,settings,raw,signature):
    if len(raw)>65536: err(413,"BODY_TOO_LARGE","Webhook body is too large.")
    try:
        pieces = dict(x.strip().split("=",1) for x in signature.split(","))
        t = int(pieces["t"])
        provided = pieces["v1"]
    except (ValueError,KeyError,AttributeError):
        err(401,"INVALID_SIGNATURE","Invalid signature header.")
    if abs(time.time()-t)>settings.webhook_max_age:
        err(401,"STALE_SIGNATURE","Webhook timestamp outside allowed window.")
    expected = hmac.new(settings.webhook_secret.encode(),str(t).encode()+b"."+raw,hashlib.sha256).hexdigest()
    if not hmac.compare_digest(expected,provided):
        err(401,"INVALID_SIGNATURE","Webhook signature mismatch.")
    try:
        event=PaymentEvent.model_validate_json(raw)
    except ValidationError:
        err(422,"INVALID_PAYMENT","Invalid payment event body.")
    with db.write() as c:
        if c.execute("SELECT 1 FROM payment_events WHERE id=?",(event.id,)).fetchone():
            err(409,"REPLAYED_EVENT","Event was already processed; no changes made.")
        o=get_order(c,event.data.order_id)
        if Decimal(o["total"]) != event.data.amount:
            err(409,"AMOUNT_MISMATCH","Payment amount does not match the order total.")
        if o["status"]=="CANCELLED":
            err(409,"ORDER_CANCELLED","Cannot apply payment to a cancelled order.")
        now=time.time()
        c.execute("INSERT INTO payment_events VALUES(?,?,?,?)",(event.id,o["id"],hashlib.sha256(raw).hexdigest(),now))
        if not o["paid"]:
            c.execute("UPDATE orders SET paid=1,updated_at=? WHERE id=?",(now,o["id"]))
            emit(c,o["id"],"payment",settings,now)
        return {"received":True,"order_id":o["id"],"payment_status":"SUCCEEDED","already_paid":bool(o["paid"])}
