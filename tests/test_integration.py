import concurrent.futures
import hashlib
import hmac
import json
import tempfile
import time
import unittest
from dataclasses import replace
from unittest.mock import patch
from fastapi.testclient import TestClient
from app.config import Settings
from app.main import create_app
from app.security import issue_token

SECRET="whsec_aiopen_r2_test"

def auth(a): return {"Authorization":"Bearer "+a["token"]}

def signed(body,t=None):
    raw=json.dumps(body,separators=(",",":")).encode()
    t=int(time.time()) if t is None else t
    sig=hmac.new(SECRET.encode(),str(t).encode()+b"."+raw,hashlib.sha256).hexdigest()
    return raw,{"X-Signature":f"t={t},v1={sig}","Content-Type":"application/json"}

class TestTomato(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.settings=Settings(db_path=self.tmp.name+"/db.sqlite",jwt_secret="test-secret-with-enough-entropy-12345",webhook_secret=SECRET,enable_eval=True,offer_ttl=1.4,poll_seconds=.03,rate_limit=0)
        self.app=create_app(self.settings)
        self.client=TestClient(self.app)
        self.client.__enter__()
        self.n=0
    def tearDown(self):
        self.client.__exit__(None,None,None)
        self.tmp.cleanup()

    def actors(self,riders=2,capacity=2):
        r=self.client.post("/api/eval/actors",json={"riders":riders,"restaurants":1,"customers":2,"near":{"lat":13,"lng":80},"rider_capacity":capacity})
        self.assertEqual(r.status_code,200,r.text)
        return r.json()

    def order(self,a,key=None):
        self.n+=1
        body={"restaurant_id":a["restaurants"][0]["id"],"total":120,"pickup":{"lat":13,"lng":80},"dropoff":{"lat":13.01,"lng":80.01}}
        headers={**auth(a["customers"][0]),"Idempotency-Key":key or f"k{self.n}"}
        r=self.client.post("/api/orders",json=body,headers=headers)
        self.assertIn(r.status_code,[200,201],r.text)
        return r.json()["id"],body,headers

    def payment(self,oid,eventid=None):
        data={"id":eventid or "evt-"+oid,"type":"payment.succeeded","data":{"order_id":oid,"amount":120}}
        raw,headers=signed(data)
        return self.client.post("/api/payments/webhook",content=raw,headers=headers)

    def status(self,a,oid,status):
        return self.client.post(f"/api/orders/{oid}/status",json={"status":status},headers=auth(a))

    def ready(self,a):
        oid,_,_=self.order(a)
        self.assertEqual(self.payment(oid).status_code,200)
        for s in ("ACCEPTED","READY"):
            r=self.status(a["restaurants"][0],oid,s)
            self.assertEqual(r.status_code,200,r.text)
        return oid

    def offers(self,rider):
        return self.client.get(f"/api/riders/{rider['id']}/offers",headers=auth(rider)).json()["offers"]

    def wait_offer(self,rider,timeout=4):
        end=time.monotonic()+timeout
        while time.monotonic()<end:
            result=self.offers(rider)
            if result: return result
            time.sleep(.03)
        self.fail("Offer not received")

    def accept(self,rider,offer):
        return self.client.post(f"/api/riders/{rider['id']}/offers/{offer['offer_id']}/accept",headers=auth(rider))

    def test_auth_idempotency_and_state(self):
        a=self.actors(); oid,body,headers=self.order(a,"same")
        again=self.client.post("/api/orders",headers=headers,json=body)
        self.assertEqual(again.status_code,200)
        self.assertEqual(again.json()["id"],oid)
        body["total"]=999
        self.assertEqual(self.client.post("/api/orders",headers=headers,json=body).status_code,409)
        self.assertEqual(self.client.get(f"/api/orders/{oid}").status_code,401)
        self.assertEqual(self.client.get(f"/api/orders/{oid}",headers=auth(a["customers"][1])).status_code,403)
        self.assertEqual(self.status(a["restaurants"][0],oid,"READY").status_code,409)
        self.assertEqual(self.status(a["restaurants"][0],oid,"ACCEPTED").status_code,409)
        self.assertEqual(self.payment(oid).status_code,200)
        self.assertEqual(self.payment(oid).status_code,409)
        self.assertEqual(self.status(a["restaurants"][0],oid,"ACCEPTED").status_code,200)
        self.assertEqual(self.status(a["customers"][0],oid,"CANCELLED").status_code,200)

    def test_forged_stale_wrong_amount(self):
        a=self.actors(); oid,_,_=self.order(a)
        event={"id":"fake","type":"payment.succeeded","data":{"order_id":oid,"amount":120}}
        raw,headers=signed(event)
        self.assertEqual(self.client.post("/api/payments/webhook",content=raw+b" ",headers=headers).status_code,401)
        raw,headers=signed(event,int(time.time())-400)
        self.assertEqual(self.client.post("/api/payments/webhook",content=raw,headers=headers).status_code,401)
        event["data"]["amount"]=121
        raw,headers=signed(event)
        self.assertEqual(self.client.post("/api/payments/webhook",content=raw,headers=headers).status_code,409)
        self.assertFalse(self.client.get(f"/api/orders/{oid}",headers=auth(a["customers"][0])).json()["paid"])

    def test_capacity_and_parallel_accepts(self):
        a=self.actors(1,2); rider=a["riders"][0]
        ids=[self.ready(a) for _ in range(5)]
        end=time.monotonic()+1
        while len(self.offers(rider))<2 and time.monotonic()<end: time.sleep(.03)
        offers=self.offers(rider)
        self.assertEqual(len(offers),2)
        with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
            results=list(pool.map(lambda offer:self.accept(rider,offer),offers*5))
        self.assertTrue(all(r.status_code==200 for r in results),[r.text for r in results])
        with self.app.state.db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM orders WHERE rider_id=? AND status='READY'",(rider["id"],)).fetchone()[0],2)
            self.assertEqual(c.execute("SELECT MAX(n) FROM (SELECT COUNT(*) n FROM offers WHERE state='ACCEPTED' GROUP BY order_id)").fetchone()[0],1)
        first=offers[0]["order_id"]
        self.assertEqual(self.status(rider,first,"PICKED_UP").status_code,200)
        self.assertEqual(self.status(rider,first,"DELIVERED").status_code,200)
        self.assertTrue(self.wait_offer(rider))
        self.assertEqual(len(ids),5)

    def test_timeout_reassign_nearest_and_offline(self):
        a=self.actors(3,1); r1,r2,r3=a["riders"]
        for rider,lat in ((r1,13),(r2,13.01),(r3,13.001)):
            self.client.post(f"/api/riders/{rider['id']}/location",json={"lat":lat,"lng":80},headers=auth(rider))
        with self.app.state.db.write() as c:
            c.execute("UPDATE actors SET last_ping=? WHERE id=?",(time.time()-61,r3["id"]))
        oid=self.ready(a)
        off=self.wait_offer(r1)[0]
        self.assertEqual(off["order_id"],oid)
        next_offer=self.wait_offer(r2)[0]
        self.assertEqual(next_offer["order_id"],oid)
        self.assertEqual(self.accept(r1,off).status_code,409)
        self.assertEqual(self.accept(r2,next_offer).status_code,200)
        self.assertFalse(self.offers(r3))
        self.assertEqual(self.client.get(f"/api/riders/{r3['id']}",headers=auth(r3)).json()["online"],False)

    def test_grounded_tracking(self):
        a=self.actors(1); rider=a["riders"][0]; oid=self.ready(a)
        self.assertEqual(self.accept(rider,self.wait_offer(rider)[0]).status_code,200)
        customer=a["customers"][0]
        before=self.client.get(f"/api/orders/{oid}",headers=auth(customer)).json()
        self.assertIsNotNone(before["eta_seconds"])
        self.status(rider,oid,"PICKED_UP")
        self.client.post(f"/api/riders/{rider['id']}/location",json={"lat":13.009,"lng":80.009},headers=auth(rider))
        after=self.client.get(f"/api/orders/{oid}",headers=auth(customer)).json()
        self.assertLess(after["eta_seconds"],before["eta_seconds"])
        response=self.client.post("/api/support/ask",json={"order_id":oid,"question":"Why is it late?"},headers=auth(customer)).json()
        self.assertEqual(response["status"],"PICKED_UP")
        self.assertEqual(response["source"],"live_order_database")
        self.assertEqual(response["delay_reason"],"OUT_FOR_DELIVERY")
        with self.app.state.db.read() as c:
            self.assertTrue(c.execute("SELECT 1 FROM tracking_events WHERE order_id=? AND kind='location'",(oid,)).fetchone())
        self.assertEqual(self.status(rider,oid,"DELIVERED").json()["eta_seconds"],0)

    def test_optional_model_tool_routing(self):
        from app.support import choose_intent
        cfg=replace(self.settings,support_llm_url="https://example.invalid/chat/completions",support_llm_model="test-model")
        with patch("app.support.httpx.post") as post:
            response=post.return_value
            response.json.return_value={"choices":[{"message":{"tool_calls":[{"function":{"name":"classify_delay"}}]}}]}
            self.assertEqual(choose_intent(cfg,"How long?"),("delay","model_tool_call"))
            response.json.return_value={"choices":[{"message":{"tool_calls":[{"function":{"name":"unknown"}}]}}]}
            self.assertEqual(choose_intent(cfg,"Where is my order?"),("track","local_fallback"))

    def test_mixed_parallel_writes(self):
        a=self.actors(4,2)
        body={"restaurant_id":a["restaurants"][0]["id"],"total":120}
        def submit(i):
            headers={**auth(a["customers"][i%2]),"Idempotency-Key":f"burst-{i}"}
            r=self.client.post("/api/orders",json=body,headers=headers)
            if r.status_code != 201:
                return r.status_code,r.text
            oid=r.json()["id"]
            payment=self.payment(oid)
            if payment.status_code != 200:
                return payment.status_code,payment.text
            rider=a["riders"][i%4]
            ping=self.client.post(f"/api/riders/{rider['id']}/location",
                json={"lat":13,"lng":80},headers=auth(rider))
            return ping.status_code,oid
        with concurrent.futures.ThreadPoolExecutor(max_workers=24) as pool:
            results=list(pool.map(submit,range(100)))
        self.assertTrue(all(code==200 for code,_ in results),results)
        self.assertEqual(len({oid for _,oid in results}),100)
        with self.app.state.db.read() as c:
            self.assertEqual(c.execute("SELECT COUNT(*) FROM orders WHERE paid=1").fetchone()[0],100)

    def test_pooled_read_snapshot_is_released(self):
        self.actors()
        db=self.app.state.db
        with db.read() as c:
            c.execute("BEGIN")
            before=c.execute("SELECT COUNT(*) FROM actors").fetchone()[0]
        self.actors()
        with db.read() as c:
            self.assertFalse(c.in_transaction)
            self.assertGreater(c.execute("SELECT COUNT(*) FROM actors").fetchone()[0],before)

    def test_signed_claims_still_require_database_actor(self):
        a=self.actors(1)
        rider=a["riders"][0]
        path=f"/api/riders/{rider['id']}/offers"
        missing={"token":issue_token(self.settings,"nonexistent","admin")}
        wrong={"token":issue_token(self.settings,rider["id"],"admin")}
        for invalid in (missing,wrong):
            self.assertEqual(self.client.get(path,headers=auth(invalid)).status_code,401)
            self.assertEqual(self.client.post(f"/api/riders/{rider['id']}/location",
                headers=auth(invalid),json={"lat":13,"lng":80}).status_code,401)
        self.assertEqual(self.client.get(path,headers=auth(a["customers"][0])).status_code,403)
        self.assertEqual(self.client.get(path,headers=auth(rider)).status_code,200)

    def test_asgi_rate_limit(self):
        with tempfile.TemporaryDirectory() as folder:
            cfg=replace(self.settings,db_path=folder+"/rate.db",rate_limit=2)
            with TestClient(create_app(cfg)) as client:
                a=client.post("/api/eval/actors",json={"riders":1,"restaurants":0,
                    "customers":0,"near":{"lat":13,"lng":80},"rider_capacity":2}).json()
                rider=a["riders"][0]
                path=f"/api/riders/{rider['id']}/offers"
                # Fixed clock to avoid a clock-minute boundary during the test.
                now=time.time()
                with patch("app.main.time.time",return_value=now):
                    self.assertEqual(client.get(path,headers=auth(rider)).status_code,200)
                    self.assertEqual(client.get(path,headers=auth(rider)).status_code,200)
                    response=client.get(path,headers=auth(rider))
                    self.assertEqual(response.status_code,429)
                    self.assertEqual(response.json()["error"]["code"],"RATE_LIMITED")
                    self.assertIn("Retry-After",response.headers)
                self.assertEqual(client.get("/health").status_code,200)

    def test_concurrent_idempotency(self):
        a=self.actors(); body={"restaurant_id":a["restaurants"][0]["id"],"total":30}
        headers={**auth(a["customers"][0]),"Idempotency-Key":"parallel"}
        with concurrent.futures.ThreadPoolExecutor(max_workers=12) as pool:
            results=list(pool.map(lambda _:self.client.post("/api/orders",json=body,headers=headers),range(12)))
        self.assertEqual(sum(r.status_code==201 for r in results),1)
        self.assertEqual(len({r.json()["id"] for r in results}),1)

if __name__=="__main__": unittest.main()
