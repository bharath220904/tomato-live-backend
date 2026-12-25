"""Run on a trusted server to bootstrap an administrator."""
from app.config import Settings
from app.db import Database
from app.main import create_actor
import json
s=Settings()
s.validate()
db=Database(s.db_path)
db.init()
with db.write() as c:
    print(json.dumps(create_actor(c,s,"admin"),indent=2))
