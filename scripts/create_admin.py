"""Run on a trusted server to bootstrap an administrator."""
from app.config import Settings
from app.db import Database
from app.main import create_actor
import json
s=Settings()
s.validate()
db=Database(s.db_path)
db.init()
try:
    with db.write() as c:
        result = create_actor(c,s,"admin")
    print(json.dumps(result,indent=2))
finally:
    db.close()
