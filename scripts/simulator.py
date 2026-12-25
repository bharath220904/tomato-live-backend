"""Run against a local or deployed API: python -m scripts.simulator --url http://localhost:8000."""
import argparse
import asyncio
import hashlib
import hmac
import json
import math
import random
import time
import uuid
import httpx

def auth(a): return {"Authorization":"Bearer "+a["token"]}

async def run(url,orders_n,riders_n,secret,timeout):
    started=time.monotonic()
    rng=random.Random(42)
    counts={"created":0,"delivered":0,"duplicate_assignments":0,"capacity_violations":0}
    assignments={}
    delivery_ids=set()
    active={}
    stop=asyncio.Event()
    async with httpx.AsyncClient(base_url=url,timeout=30,trust_env=not ("localhost" in url or "127.0.0.1" in url),limits=httpx.Limits(max_connections=80,max_keepalive_connections=80)) as client:
        async def request(method,path,**kwargs):
            r=await client.request(method,path,**kwargs)
            if r.status_code>=400:
                raise RuntimeError(f"{method} {path}: {r.status_code} {r.text[:500]}")
            return r.json()
        actors=await request("POST","/api/eval/actors",json={"riders":riders_n,"restaurants":max(1,min(10,orders_n)),"customers":max(1,min(50,orders_n)),"near":{"lat":13.05,"lng":80.23},"rider_capacity":2})
        sem=asyncio.Semaphore(24)
        rider_positions={r["id"]:(13.05+rng.uniform(-.02,.02),80.23+rng.uniform(-.02,.02)) for r in actors["riders"]}
        def payment(oid,amount):
            body=json.dumps({"id":str(uuid.uuid4()),"type":"payment.succeeded","data":{"order_id":oid,"amount":amount}},separators=(",",":")).encode()
            t=int(time.time())
            sig=hmac.new(secret.encode(),str(t).encode()+b"."+body,hashlib.sha256).hexdigest()
            return body,{"X-Signature":f"t={t},v1={sig}","Content-Type":"application/json"}
        async def order(i):
            async with sem:
                customer=actors["customers"][i%len(actors["customers"])]
                restaurant=actors["restaurants"][i%len(actors["restaurants"])]
                pickup={"lat":13.05+rng.uniform(-.015,.015),"lng":80.23+rng.uniform(-.015,.015)}
                dropoff={"lat":pickup["lat"]+.005,"lng":pickup["lng"]-.005}
                o=await request("POST","/api/orders",headers={**auth(customer),"Idempotency-Key":str(uuid.uuid4())},json={"restaurant_id":restaurant["id"],"total":100+i%20,"pickup":pickup,"dropoff":dropoff})
                counts["created"]+=1
                raw,h=payment(o["id"],o["total"])
                await request("POST","/api/payments/webhook",content=raw,headers=h)
                for status in ("ACCEPTED","READY"):
                    await request("POST",f"/api/orders/{o['id']}/status",headers=auth(restaurant),json={"status":status})
        async def rider(r):
            rid=r["id"]; lat,lng=rider_positions[rid]; next_ping=0
            while not stop.is_set():
                now=time.monotonic()
                if now>=next_ping:
                    lat+=rng.uniform(-.0002,.0002); lng+=rng.uniform(-.0002,.0002)
                    await request("POST",f"/api/riders/{rid}/location",headers=auth(r),json={"lat":lat,"lng":lng})
                    next_ping=now+5
                offers=(await request("GET",f"/api/riders/{rid}/offers",headers=auth(r)))["offers"]
                async def handle(offer):
                    oid=offer["order_id"]
                    response=await client.post(f"/api/riders/{rid}/offers/{offer['offer_id']}/accept",headers=auth(r))
                    if response.status_code==409: return
                    response.raise_for_status()
                    if oid in assignments and assignments[oid]!=rid:
                        counts["duplicate_assignments"]+=1
                    if oid in delivery_ids: return
                    assignments[oid]=rid
                    active[rid]=active.get(rid,0)+1
                    if active[rid]>r["capacity"]: counts["capacity_violations"]+=1
                    await request("POST",f"/api/orders/{oid}/status",headers=auth(r),json={"status":"PICKED_UP"})
                    await asyncio.sleep(.15)
                    await request("POST",f"/api/orders/{oid}/status",headers=auth(r),json={"status":"DELIVERED"})
                    active[rid]-=1
                    delivery_ids.add(oid)
                    counts["delivered"]+=1
                await asyncio.gather(*(handle(o) for o in offers))
                await asyncio.sleep(.6+rng.random()*.3)
        tasks=[asyncio.create_task(rider(r)) for r in actors["riders"]]
        try:
            await asyncio.wait_for(asyncio.gather(*(order(i) for i in range(orders_n))),timeout=timeout)
            while counts["delivered"]<orders_n and time.monotonic()-started<timeout:
                for task in tasks:
                    if task.done(): task.result()
                await asyncio.sleep(.3)
        finally:
            stop.set()
            results=await asyncio.gather(*tasks,return_exceptions=True)
            failures=[str(x) for x in results if isinstance(x,Exception)]
        result={**counts,"unique_assignments":len(assignments),"duration_seconds":round(time.monotonic()-started,2),"riders":riders_n,"requested_orders":orders_n,"rider_failures":failures}
        print(json.dumps(result,indent=2))
        if failures or counts["delivered"]!=orders_n or counts["duplicate_assignments"] or counts["capacity_violations"]:
            raise SystemExit(1)

if __name__=="__main__":
    p=argparse.ArgumentParser()
    p.add_argument("--url",default="http://127.0.0.1:8000")
    p.add_argument("--orders",type=int,default=200)
    p.add_argument("--riders",type=int,default=100)
    p.add_argument("--secret",default="whsec_aiopen_r2_test")
    p.add_argument("--timeout",type=int,default=120)
    a=p.parse_args()
    asyncio.run(run(a.url,a.orders,a.riders,a.secret,a.timeout))
