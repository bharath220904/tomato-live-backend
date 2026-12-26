import asyncio
from contextlib import asynccontextmanager
import hashlib
import json
import logging
import threading
import time
from typing import Annotated
from pathlib import Path
from fastapi import FastAPI, Depends, Header, Request, Response
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, StreamingResponse, FileResponse
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.concurrency import run_in_threadpool
from starlette.datastructures import Headers
from anyio import to_thread
from .config import Settings
from .db import Database
from .dispatch import accept_offer,worker
from .errors import ApiError,err
from .geo import put_location
from .models import ActorsRequest, AdminActor, CreateOrder, Coordinates, StatusRequest, SupportRequest
from .orders import authorize_order,create_order,get_order,set_status
from .payments import process_payment
from .security import actor,resolve_actor,issue_token,new_id,own_rider,role
from .support import ask,classify_delay
from .tracking import emit,snapshot

log=logging.getLogger(__name__)

def create_actor(c,settings,kind,capacity=1,location=None):
    aid=new_id()
    now=time.time()
    lat,lng=(location.lat,location.lng) if location else (None,None)
    c.execute("INSERT INTO actors(id,role,capacity,lat,lng) VALUES(?,?,?,?,?)",(aid,kind,capacity,lat,lng))
    if kind=="rider" and location:
        put_location(c,aid,lat,lng,now)
    result={"id":aid,"token":issue_token(settings,aid,kind)}
    if kind=="rider": result["capacity"]=capacity
    return result

def error_response(status,code,message,details=None):
    content={"error":{"code":code,"message":message}}
    if details is not None: content["error"]["details"]=details
    return JSONResponse(status_code=status,content=content)

class RateLimiter:
    """Fixed one-minute windows; local to a process, not a distributed quota."""
    def __init__(self):
        self.lock=threading.Lock()
        self.window=-1
        self.counts={}
    def allow(self,key,limit):
        minute=int(time.time()//60)
        with self.lock:
            if minute!=self.window:
                self.window=minute
                self.counts.clear()
            self.counts[key]=self.counts.get(key,0)+1
            return self.counts[key]<=limit

class RateLimitMiddleware:
    """Direct ASGI middleware; avoids per-request streaming/task wrappers."""
    def __init__(self, app, settings, limiter):
        self.app, self.settings, self.limiter = app, settings, limiter

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and self.settings.rate_limit > 0:
            path = scope["path"]
            if path.startswith("/api/") and path not in {"/api/eval/actors", "/api/payments/webhook"}:
                auth = Headers(scope=scope).get("authorization")
                client = scope.get("client")
                key = hashlib.sha256(auth.encode()).hexdigest() if auth else (client[0] if client else "unknown")
                if not self.limiter.allow(key, self.settings.rate_limit):
                    response = error_response(429,"RATE_LIMITED","Too many requests; retry next minute.")
                    response.headers["Retry-After"] = str(60-int(time.time())%60)
                    await response(scope, receive, send)
                    return
        await self.app(scope, receive, send)

def create_app(settings: Settings | None = None):
    settings=settings or Settings()
    db=Database(settings.db_path)
    limiter=RateLimiter()

    @asynccontextmanager
    async def lifespan(app):
        settings.validate()
        db.init()
        # Tiny SQLite operations do not benefit from 40 competing threads.
        # Limit the synchronous HTTP worker pool to avoid CPU oversubscription.
        thread_limiter = to_thread.current_default_thread_limiter()
        previous_tokens = thread_limiter.total_tokens
        thread_limiter.total_tokens = settings.http_worker_threads
        stop=asyncio.Event()
        task=asyncio.create_task(worker(db,settings,stop),name="dispatch-worker")
        app.state.worker_task=task
        try:
            yield
        finally:
            stop.set()
            try:
                await task
            finally:
                db.close()
                thread_limiter.total_tokens = previous_tokens

    app=FastAPI(title="Tomato Live",version="1.0.0",description="Order dispatch and live tracking API.",lifespan=lifespan)
    app.state.db=db
    app.state.settings=settings

    @app.exception_handler(ApiError)
    async def api_error(request,exc):
        return error_response(exc.status,exc.code,exc.message,exc.details)

    @app.exception_handler(RequestValidationError)
    async def validation_error(request,exc):
        details=[{"field":".".join(map(str,e["loc"])),"message":e["msg"]} for e in exc.errors()]
        return error_response(422,"VALIDATION_ERROR","Request validation failed.",details)

    @app.exception_handler(StarletteHTTPException)
    async def http_error(request,exc):
        return error_response(exc.status_code,"HTTP_ERROR",str(exc.detail))

    @app.exception_handler(Exception)
    async def unexpected(request,exc):
        log.exception("Unhandled API error")
        return error_response(500,"INTERNAL_ERROR","Unexpected server error.")

    app.add_middleware(RateLimitMiddleware, settings=settings, limiter=limiter)

    @app.get("/",tags=["Health"])
    def root(): return {"service":"Tomato Live","docs":"/docs","health":"/health"}

    @app.get("/dashboard",include_in_schema=False)
    def dashboard():
        if not settings.enable_eval:
            err(404,"NOT_FOUND","Evaluation dashboard is disabled.")
        return FileResponse(Path(__file__).with_name("dashboard.html"),media_type="text/html")

    @app.get("/health",tags=["Health"])
    def health():
        with db.read() as c: c.execute("SELECT 1").fetchone()
        task=getattr(app.state,"worker_task",None)
        if task is None or task.done():
            err(503,"WORKER_UNAVAILABLE","Dispatch worker is not running.")
        return {"status":"ok","worker":"running"}

    @app.post("/api/eval/actors",tags=["Evaluation"])
    def actors(body: ActorsRequest):
        if not settings.enable_eval: err(404,"NOT_FOUND","Evaluation hooks are disabled.")
        with db.write() as c:
            return {
                "riders":[create_actor(c,settings,"rider",body.rider_capacity,body.near) for _ in range(body.riders)],
                "restaurants":[create_actor(c,settings,"restaurant",location=body.near) for _ in range(body.restaurants)],
                "customers":[create_actor(c,settings,"customer",location=body.near) for _ in range(body.customers)],
            }

    @app.post("/api/admin/actors",tags=["Admin"],status_code=201)
    def admin_actor(body: AdminActor,principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        role(principal,"admin")
        with db.write() as c:
            return create_actor(c,settings,body.role,body.capacity,body.location)

    @app.post("/api/orders",tags=["Orders"],status_code=201)
    def orders(body: CreateOrder,response: Response,
               idempotency_key: Annotated[str,Header(alias="Idempotency-Key",min_length=1,max_length=200)],
               principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        role(principal,"customer")
        if not idempotency_key.strip(): err(422,"INVALID_IDEMPOTENCY_KEY","Key must not be blank.")
        data,created=create_order(db,settings,principal,body,idempotency_key)
        if not created:
            response.status_code=200
            response.headers["Idempotent-Replay"]="true"
        return data

    @app.get("/api/orders/{order_id}",tags=["Orders"])
    def order_detail(order_id: str,principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        with db.read() as c:
            o=get_order(c,order_id)
            authorize_order(principal,o)
            return snapshot(c,o,settings)

    @app.post("/api/orders/{order_id}/status",tags=["Orders"])
    def status(order_id: str,body: StatusRequest,principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        return set_status(db,settings,principal,order_id,body.status)

    @app.post("/api/riders/{rider_id}/location",tags=["Riders"])
    def location(rider_id: str,body: Coordinates,principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        own_rider(principal,rider_id)
        with db.write() as c:
            now=time.time()
            if not put_location(c,rider_id,body.lat,body.lng,now): err(404,"RIDER_NOT_FOUND","Rider not found.")
            for o in c.execute("SELECT id FROM orders WHERE rider_id=? AND status IN ('READY','PICKED_UP')",(rider_id,)):
                emit(c,o["id"],"location",settings,now)
            return {"id":rider_id,"lat":body.lat,"lng":body.lng,"online":True,"timestamp":now}

    @app.get("/api/riders/{rider_id}",tags=["Riders"])
    def rider_detail(rider_id: str,principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        own_rider(principal,rider_id)
        with db.read() as c:
            r=c.execute("SELECT * FROM actors WHERE id=? AND role='rider'",(rider_id,)).fetchone()
            if not r: err(404,"RIDER_NOT_FOUND","Rider not found.")
            now=time.time()
            return {"id":rider_id,"capacity":r["capacity"],"lat":r["lat"],"lng":r["lng"],"last_ping":r["last_ping"],"online":r["last_ping"] is not None and r["last_ping"]>now-settings.offline_seconds}

    @app.get("/api/riders/{rider_id}/offers",tags=["Dispatch"])
    def offers(rider_id: str,principal=Depends(actor)):
        with db.read() as c:
            principal=resolve_actor(db,principal,connection=c)
            own_rider(principal,rider_id)
            rows=c.execute("""SELECT id AS offer_id, order_id FROM offers
                WHERE rider_id=? AND state='PENDING' AND expires_at>? ORDER BY created_at""",(rider_id,time.time())).fetchall()
            return {"offers":[dict(r) for r in rows]}

    @app.post("/api/riders/{rider_id}/offers/{offer_id}/accept",tags=["Dispatch"])
    def accept(rider_id: str,offer_id: str,principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        own_rider(principal,rider_id)
        return accept_offer(db,settings,rider_id,offer_id)

    @app.post("/api/payments/webhook",tags=["Payments"])
    async def payment(request: Request,x_signature: Annotated[str|None,Header(alias="X-Signature")]=None):
        raw=await request.body()
        return await run_in_threadpool(process_payment,db,settings,raw,x_signature)

    @app.get("/api/orders/{order_id}/track",tags=["Tracking"],response_class=StreamingResponse,
             responses={200:{"content":{"text/event-stream":{}},"description":"SSE stream of JSON messages"}})
    async def track(order_id: str,request: Request,principal=Depends(actor),
                    last_event_id: Annotated[int|None,Header(alias="Last-Event-ID",ge=0)]=None):
        # Authorization happens before response headers are sent.
        def initial():
            identity=resolve_actor(db,principal)
            with db.read() as c:
                c.execute("BEGIN")
                o=get_order(c,order_id)
                authorize_order(identity,o)
                seq=c.execute("SELECT COALESCE(MAX(seq),0) FROM tracking_events WHERE order_id=?",(order_id,)).fetchone()[0]
                return snapshot(c,o,settings),seq
        initial_data,latest=await asyncio.to_thread(initial)
        def read_events(cursor):
            with db.read() as c:
                events=c.execute("SELECT seq,payload FROM tracking_events WHERE order_id=? AND seq>? ORDER BY seq LIMIT 100",(order_id,cursor)).fetchall()
                return [(e["seq"],e["payload"]) for e in events]
        def current():
            with db.read() as c:
                return snapshot(c,get_order(c,order_id),settings)
        def frame(data,seq=None):
            return (f"id: {seq}\n" if seq is not None else "")+f"data: {json.dumps(data,separators=(',',':'))}\n\n"
        async def stream():
            cursor=latest if last_event_id is None or last_event_id>latest else last_event_id
            online=initial_data["rider_online"]
            if last_event_id is None or last_event_id>latest:
                yield frame({**initial_data,"type":"snapshot"},latest)
            heartbeat=time.monotonic()
            while not await request.is_disconnected():
                events=await asyncio.to_thread(read_events,cursor)
                for seq,payload in events:
                    data=json.loads(payload)
                    online=data["rider_online"]
                    yield frame(data,seq)
                    cursor=seq
                    heartbeat=time.monotonic()
                # Detect online/offline changes even if no further ping arrives.
                if time.monotonic()-heartbeat>=5:
                    data=await asyncio.to_thread(current)
                    if data["rider_online"]!=online:
                        online=data["rider_online"]
                        yield frame({**data,"type":"connectivity"})
                    else:
                        yield ": heartbeat\n\n"
                    heartbeat=time.monotonic()
                await asyncio.sleep(0.4)
        return StreamingResponse(stream(),media_type="text/event-stream",headers={"Cache-Control":"no-cache","X-Accel-Buffering":"no"})

    @app.post("/api/support/ask",tags=["Support"])
    def support(body: SupportRequest,principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        return ask(db,settings,principal,body)

    @app.get("/api/admin/delays",tags=["Admin"])
    def delays(principal=Depends(actor)):
        principal=resolve_actor(db,principal)
        role(principal,"admin")
        with db.read() as c:
            rows=c.execute("SELECT * FROM orders WHERE status NOT IN ('DELIVERED','CANCELLED') ORDER BY created_at LIMIT 1000").fetchall()
            return {"orders":[{"order_id":o["id"],"delay_reason":classify_delay(snapshot(c,o,settings))} for o in rows]}

    return app

app=create_app()
