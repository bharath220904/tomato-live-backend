import time
import uuid
import jwt
from fastapi import Depends, Request
from fastapi.security import HTTPBearer, HTTPAuthorizationCredentials
from .errors import err

bearer = HTTPBearer(auto_error=False)

def issue_token(settings, actor_id, role):
    now = int(time.time())
    return jwt.encode({"sub": actor_id, "role": role, "iat": now, "exp": now + 86400}, settings.jwt_secret, algorithm="HS256")

def actor(request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(bearer)):
    if not credentials:
        err(401, "UNAUTHENTICATED", "A Bearer token is required.")
    try:
        claims = jwt.decode(credentials.credentials, request.app.state.settings.jwt_secret, algorithms=["HS256"], options={"require": ["sub", "role", "exp", "iat"]})
    except jwt.InvalidTokenError:
        err(401, "INVALID_TOKEN", "Token is invalid or expired.")
    with request.app.state.db.read() as c:
        row = c.execute("SELECT * FROM actors WHERE id=?", (claims["sub"],)).fetchone()
    if row is None or row["role"] != claims["role"]:
        err(401, "INVALID_TOKEN", "Actor does not exist.")
    return dict(row)

def role(actor, *allowed):
    if actor["role"] not in allowed:
        err(403, "FORBIDDEN", "This role cannot perform the requested action.")

def own_rider(actor, rider_id):
    if actor["role"] != "admin" and (actor["role"] != "rider" or actor["id"] != rider_id):
        err(403, "FORBIDDEN", "This rider belongs to another actor.")

def new_id():
    return str(uuid.uuid4())
