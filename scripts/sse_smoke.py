"""Live HTTP/SSE integration check; execute against an already running instance."""
import argparse
import asyncio
import hashlib
import hmac
import json
import time
import uuid
import httpx

def hdr(actor): return {"Authorization":"Bearer "+actor["token"]}

async def check(url,secret):
    async with httpx.AsyncClient(base_url=url,timeout=15,trust_env=not ("localhost" in url or "127.0.0.1" in url)) as c:
        async def req(method,path,**kw):
            r=await c.request(method,path,**kw)
            r.raise_for_status()
            return r.json()
        a=await req("POST","/api/eval/actors",json={"riders":1,"restaurants":1,"customers":1,"near":{"lat":13.05,"lng":80.23},"rider_capacity":2})
        rider,rest,customer=a["riders"][0],a["restaurants"][0],a["customers"][0]
        o=await req("POST","/api/orders",headers={**hdr(customer),"Idempotency-Key":str(uuid.uuid4())},json={"restaurant_id":rest["id"],"total":100,"dropoff":{"lat":13.06,"lng":80.24}})
        oid=o["id"]
        raw=json.dumps({"id":str(uuid.uuid4()),"type":"payment.succeeded","data":{"order_id":oid,"amount":100}}).encode()
        t=int(time.time())
        sig=hmac.new(secret.encode(),str(t).encode()+b"."+raw,hashlib.sha256).hexdigest()
        await req("POST","/api/payments/webhook",content=raw,headers={"X-Signature":f"t={t},v1={sig}"})
        async def update():
            await asyncio.sleep(.25)
            for s in ("ACCEPTED","READY"):
                await req("POST",f"/api/orders/{oid}/status",headers=hdr(rest),json={"status":s})
            for _ in range(100):
                offers=(await req("GET",f"/api/riders/{rider['id']}/offers",headers=hdr(rider)))["offers"]
                offer=next((x for x in offers if x["order_id"]==oid),None)
                if offer: break
                await asyncio.sleep(.1)
            else: raise RuntimeError("No offer")
            await req("POST",f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",headers=hdr(rider))
            await req("POST",f"/api/orders/{oid}/status",headers=hdr(rider),json={"status":"PICKED_UP"})
            await req("POST",f"/api/riders/{rider['id']}/location",headers=hdr(rider),json={"lat":13.059,"lng":80.239})
            await req("POST",f"/api/orders/{oid}/status",headers=hdr(rider),json={"status":"DELIVERED"})
        async with c.stream("GET",f"/api/orders/{oid}/track",headers=hdr(customer)) as stream:
            stream.raise_for_status()
            task=asyncio.create_task(update())
            received=[]
            async for line in stream.aiter_lines():
                if line.startswith("data: "):
                    data=json.loads(line[6:])
                    received.append((data["type"],data["status"],data["eta_seconds"]))
                    if data["status"]=="DELIVERED": break
            await task
        assert received[0][0]=="snapshot",received
        assert any(x[0]=="assigned" for x in received),received
        assert any(x[0]=="location" and x[2] is not None for x in received),received
        assert received[-1][2]==0,received
        print("SSE PASS:",json.dumps(received))
if __name__=="__main__":
    p=argparse.ArgumentParser();p.add_argument("--url",default="http://127.0.0.1:8000");p.add_argument("--secret",default="whsec_aiopen_r2_test")
    a=p.parse_args();asyncio.run(check(a.url,a.secret))
