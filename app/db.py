import sqlite3
import threading
from queue import LifoQueue
from contextlib import contextmanager
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS actors (
 id TEXT PRIMARY KEY, role TEXT NOT NULL CHECK(role IN ('customer','restaurant','rider','admin')),
 capacity INTEGER NOT NULL DEFAULT 1 CHECK(capacity >= 1),
 lat REAL, lng REAL, last_ping REAL
);
CREATE VIRTUAL TABLE IF NOT EXISTS rider_geo USING rtree(actor_rowid, min_lat, max_lat, min_lng, max_lng);
CREATE TABLE IF NOT EXISTS orders (
 id TEXT PRIMARY KEY, customer_id TEXT NOT NULL REFERENCES actors(id),
 restaurant_id TEXT NOT NULL REFERENCES actors(id), rider_id TEXT REFERENCES actors(id),
 status TEXT NOT NULL CHECK(status IN ('PLACED','ACCEPTED','READY','PICKED_UP','DELIVERED','CANCELLED')),
 total TEXT NOT NULL, paid INTEGER NOT NULL DEFAULT 0,
 pickup_lat REAL NOT NULL, pickup_lng REAL NOT NULL, dropoff_lat REAL NOT NULL, dropoff_lng REAL NOT NULL,
 items_json TEXT NOT NULL, idem_key TEXT NOT NULL, request_hash TEXT NOT NULL,
 created_at REAL NOT NULL, updated_at REAL NOT NULL, ready_at REAL, assigned_at REAL,
 UNIQUE(customer_id, idem_key)
);
CREATE INDEX IF NOT EXISTS orders_rider_load ON orders(rider_id,status);
CREATE TABLE IF NOT EXISTS offers (
 id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id), rider_id TEXT NOT NULL REFERENCES actors(id),
 state TEXT NOT NULL CHECK(state IN ('PENDING','ACCEPTED','EXPIRED','CANCELLED')),
 created_at REAL NOT NULL, expires_at REAL NOT NULL
);
CREATE UNIQUE INDEX IF NOT EXISTS one_pending_offer_per_order ON offers(order_id) WHERE state='PENDING';
CREATE UNIQUE INDEX IF NOT EXISTS one_accepted_offer_per_order ON offers(order_id) WHERE state='ACCEPTED';
CREATE INDEX IF NOT EXISTS offers_rider_state ON offers(rider_id,state,expires_at);
CREATE INDEX IF NOT EXISTS offers_order_history ON offers(order_id,rider_id,created_at);
CREATE TABLE IF NOT EXISTS dispatch_jobs (
 order_id TEXT PRIMARY KEY REFERENCES orders(id), due_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS dispatch_due ON dispatch_jobs(due_at);
CREATE TABLE IF NOT EXISTS payment_events (
 id TEXT PRIMARY KEY, order_id TEXT NOT NULL REFERENCES orders(id),
 payload_hash TEXT NOT NULL, received_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS tracking_events (
 seq INTEGER PRIMARY KEY AUTOINCREMENT, order_id TEXT NOT NULL REFERENCES orders(id),
 kind TEXT NOT NULL, payload TEXT NOT NULL, created_at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS tracking_order_seq ON tracking_events(order_id,seq);
CREATE INDEX IF NOT EXISTS actors_role_ping ON actors(role,last_ping);
"""

class Database:
    """One writer and a bounded pool of readers per application process.

    A process lock queues writes before they reach SQLite. The database
    transaction remains the authority for atomic order/capacity checks.
    """
    def __init__(self, path: str, reader_count: int = 6):
        self.path = path
        self._reader_count = reader_count
        self._readers = LifoQueue(maxsize=reader_count)
        self._writer = None
        self._write_lock = threading.Lock()

    def connect(self):
        # Connections are reused across threads, never concurrently shared.
        conn = sqlite3.connect(self.path, timeout=30, isolation_level=None,
                               check_same_thread=False)
        try:
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA foreign_keys=ON")
            conn.execute("PRAGMA busy_timeout=30000")
            conn.execute("PRAGMA synchronous=NORMAL")
            return conn
        except BaseException:
            conn.close()
            raise

    def init(self):
        Path(self.path).parent.mkdir(parents=True, exist_ok=True)
        try:
            self._writer = self.connect()
            self._writer.execute("PRAGMA journal_mode=WAL")
            self._writer.executescript(SCHEMA)
            for _ in range(self._reader_count):
                conn = self.connect()
                conn.execute("PRAGMA query_only=ON")
                self._readers.put_nowait(conn)
        except BaseException:
            self.close()
            raise

    def close(self):
        # Called after the server has drained requests and stopped dispatch.
        while not self._readers.empty():
            self._readers.get_nowait().close()
        if self._writer is not None:
            self._writer.close()
            self._writer = None

    @contextmanager
    def read(self):
        conn = self._readers.get()
        try:
            yield conn
        finally:
            # SSE snapshot reads may explicitly BEGIN; end that transaction
            # before reusing the connection so stale snapshots cannot leak.
            try:
                if conn.in_transaction:
                    conn.rollback()
            finally:
                self._readers.put_nowait(conn)

    @contextmanager
    def write(self):
        with self._write_lock:
            conn = self._writer
            if conn is None:
                raise RuntimeError("Database not initialized")
            try:
                conn.execute("BEGIN IMMEDIATE")
                yield conn
                conn.commit()
            except BaseException:
                conn.rollback()
                raise
