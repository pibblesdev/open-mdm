"""Web API, plus the built interface from web/dist."""
import os
from datetime import date
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import auth, db, review

app = FastAPI(title="open-mdm", docs_url=None, redoc_url=None, openapi_url=None)
COOKIE = "mdm_session"


def get_pg():
    with db.postgres() as pg:
        yield pg


def get_ch():
    ch = db.clickhouse()
    try:
        yield ch
    finally:
        ch.close()


Pg = Annotated[object, Depends(get_pg)]
Ch = Annotated[object, Depends(get_ch)]


def current_user(pg: Pg, mdm_session: Annotated[str | None, Cookie()] = None):
    user = mdm_session and auth.user_for(pg, mdm_session)
    if not user:
        raise HTTPException(401, "Sign in first")
    return user


User = Annotated[str, Depends(current_user)]


@app.exception_handler(review.Refused)
def refused(_, error):
    return JSONResponse({"detail": error.message}, error.code)


class Credentials(BaseModel):
    username: str = Field(max_length=200)
    password: str = Field(max_length=1000)


@app.post("/api/session")
def sign_in(body: Credentials, pg: Pg, response: Response):
    token = auth.sign_in(pg, body.username, body.password)
    if not token:
        raise HTTPException(401, "Wrong username or password")
    response.set_cookie(COOKIE, token, max_age=auth.SESSION_HOURS * 3600, httponly=True, samesite="strict",
                        secure=os.environ.get("MDM_HTTPS") == "1")
    return {"username": body.username}


@app.get("/api/session")
def whoami(user: User):
    return {"username": user}


@app.delete("/api/session")
def sign_out(pg: Pg, response: Response, mdm_session: Annotated[str | None, Cookie()] = None):
    if mdm_session:
        auth.sign_out(pg, mdm_session)
    response.delete_cookie(COOKIE)
    return {}


@app.get("/api/queue")
def queue(user: User, pg: Pg, ch: Ch, profile: str = "strict", days: Annotated[int, Field(ge=1, le=366)] = 30):
    first, last = pg.execute("SELECT max(read_date) - %s + 1, max(read_date) FROM file_load WHERE status = 'loaded'",
                             (days,)).fetchone()
    return {"from": first, "to": last, "items": review.queue(ch, profile, first, last) if last else []}


@app.get("/api/reads/{d}/{meter}/{channel}")
def read(user: User, pg: Pg, ch: Ch, d: date, meter: str, channel: str, profile: str = "strict"):
    return review.detail(pg, ch, profile, d, meter, channel)


class Decision(BaseModel):
    run_id: int
    values: list[str | None] = Field(max_length=288)
    reason: str = Field(max_length=500)
    allow_mismatch: bool = False


@app.post("/api/reads/{d}/{meter}/{channel}")
def decide(user: User, pg: Pg, ch: Ch, d: date, meter: str, channel: str, body: Decision, profile: str = "strict"):
    return {"run_id": review.decide(pg, ch, user, profile, d, meter, channel, body.run_id, body.values,
                                    body.reason, body.allow_mismatch)}


DIST = Path(__file__).parent.parent / "web" / "dist"
if DIST.exists():
    app.mount("/", StaticFiles(directory=DIST, html=True))
