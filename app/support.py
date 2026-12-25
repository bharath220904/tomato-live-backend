"""Deterministic intent router: tools read authoritative data, templates render it.
No LLM-generated status is ever returned; works offline without API credentials.
"""
import time
import httpx
from .errors import err
from .orders import get_order, authorize_order
from .tracking import snapshot

def get_order_data(c,settings,actor,order_id):
    o=get_order(c,order_id)
    authorize_order(actor,o)
    return snapshot(c,o,settings)

def classify_delay(data):
    status=data["status"]
    now=time.time()
    if status in {"DELIVERED","CANCELLED"}: return "ORDER_COMPLETE"
    if not data["paid"]: return "PAYMENT_PENDING"
    if status=="PLACED": return "AWAITING_RESTAURANT"
    if status=="ACCEPTED": return "FOOD_PREPARATION"
    if status=="READY" and not data["rider_id"]:
        return "RIDER_SHORTAGE" if now-(data["ready_at"] or now)>60 else "DISPATCH_IN_PROGRESS"
    if not data["rider_online"]: return "RIDER_OFFLINE"
    if status=="READY": return "RIDER_EN_ROUTE_TO_PICKUP"
    if status=="PICKED_UP": return "OUT_FOR_DELIVERY"
    return "UNKNOWN"

REASONS={
 "ORDER_COMPLETE":"The order is no longer active.",
 "PAYMENT_PENDING":"Payment has not succeeded.",
 "AWAITING_RESTAURANT":"The restaurant has not accepted the order yet.",
 "FOOD_PREPARATION":"The restaurant has accepted the order but has not marked the food ready.",
 "RIDER_SHORTAGE":"The order has been ready for over one minute without an assigned rider. The exact reason is not known.",
 "DISPATCH_IN_PROGRESS":"The food is ready and dispatch is searching for a rider.",
 "RIDER_OFFLINE":"The assigned rider has not sent a recent location update; live ETA is unavailable.",
 "RIDER_EN_ROUTE_TO_PICKUP":"A rider is assigned, but pickup has not been recorded.",
 "OUT_FOR_DELIVERY":"Pickup is recorded; delivery has not been recorded. We cannot infer traffic conditions.",
 "UNKNOWN":"The available records do not establish a reason."
}

def choose_intent(settings,question):
    fallback = "delay" if any(x in question.lower() for x in ("late","delay","taking so long","why")) else "track"
    if not (settings.support_llm_url and settings.support_llm_model):
        return fallback,"local"
    # The model only selects an allowed tool. It cannot supply the order ID,
    # modify database state, or compose the factual customer answer.
    tools=[{"type":"function","function":{"name":name,"description":desc,
           "parameters":{"type":"object","properties":{},"additionalProperties":False}}}
           for name,desc in (("get_order_data","Track the order"),("classify_delay","Explain the order delay"))]
    try:
        headers={"Authorization":f"Bearer {settings.support_llm_key}"} if settings.support_llm_key else {}
        result=httpx.post(settings.support_llm_url,headers=headers,timeout=4.0,json={
            "model":settings.support_llm_model,"messages":[
                {"role":"system","content":"Only choose the appropriate function for the question. Never answer it or add arguments."},
                {"role":"user","content":question}],
            "tools":tools,"tool_choice":"required"})
        result.raise_for_status()
        selected=result.json()["choices"][0]["message"]["tool_calls"][0]["function"]["name"]
        if selected in {"classify_delay","get_order_data"}:
            return ("delay" if selected=="classify_delay" else "track"),"model_tool_call"
    except (httpx.HTTPError,ValueError,KeyError,IndexError,TypeError,ImportError):
        pass
    return fallback,"local_fallback"

def ask(db,settings,actor,body):
    with db.read() as c:
        oid=body.order_id
        if not oid and actor["role"]=="customer":
            row=c.execute("SELECT id FROM orders WHERE customer_id=? ORDER BY created_at DESC LIMIT 1",(actor["id"],)).fetchone()
            oid=row["id"] if row else None
        if not oid: err(422,"ORDER_REQUIRED","Provide an order_id.")
        data=get_order_data(c,settings,actor,oid)
        reason=classify_delay(data)
    intent, routing_mode=choose_intent(settings,body.question)
    answer=f"Order {oid} is {data['status']}. {REASONS[reason]}"
    if data["eta_seconds"] is not None:
        answer+=f" Estimated remaining time: {data['eta_minutes']:.1f} minutes (approximate)."
    return {"answer":answer,"intent":intent,"order_id":oid,"status":data["status"],"delay_reason":reason,
            "eta_seconds":data["eta_seconds"],"tool_calls":[{"name":"get_order_data","arguments":{"order_id":oid}},{"name":"classify_delay","result":reason}],
            "source":"live_order_database","routing_mode":routing_mode}
