"""Web API, plus the built interface from web/dist."""
import os
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Annotated

from fastapi import Cookie, Depends, FastAPI, HTTPException, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import accounts, auth, billing, db, google, review

app = FastAPI(title="Open MDM", docs_url=None, redoc_url=None, openapi_url=None)
COOKIE, TICKET = "mdm_session", "mdm_google"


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
    remember(response, token)
    return {"username": body.username}


def remember(response, token):
    response.set_cookie(COOKIE, token, max_age=auth.SESSION_HOURS * 3600, httponly=True, samesite="strict", secure=https())


def https():
    return os.environ.get("MDM_HTTPS") == "1"


@app.get("/api/sign-in-options")
def sign_in_options():
    return {"google": google.settings() is not None}


@app.get("/api/google")
def google_start():
    if not google.settings():
        raise HTTPException(404, "Google sign-in isn't set up")
    url, ticket = google.start(google.settings()[0])
    response = RedirectResponse(url, 303)
    # Lax, because the browser comes back from another site.
    response.set_cookie(TICKET, ticket, max_age=google.MINUTES * 60, path="/api/google", httponly=True, samesite="lax", secure=https())
    return response


@app.get("/api/google/return")
def google_return(pg: Pg, code: str = "", state: str = "", mdm_google: Annotated[str | None, Cookie()] = None):
    if not google.settings():
        raise HTTPException(404, "Google sign-in isn't set up")
    try:
        token = google.finish(pg, *google.settings(), code, state, mdm_google)
        response = RedirectResponse("/", 303)
        remember(response, token)
    except google.Failed as e:
        response = RedirectResponse(f"/?google={e}", 303)
    response.delete_cookie(TICKET, path="/api/google")
    return response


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


@app.get("/api/bill-runs")
def bill_runs(user: User, pg: Pg):
    runs = pg.execute("""
        SELECT r.bill_run_id, r.period_start, r.period_end, r.created_at, count(b.bill_id), count(b.replaces),
               coalesce(sum(b.amount_due), 0)::text
        FROM bill_run r LEFT JOIN bill b USING (bill_run_id) GROUP BY 1 ORDER BY 1 DESC LIMIT 50""").fetchall()
    holds = pg.execute("SELECT bill_run_id, reason, count(*) FROM bill_hold WHERE bill_run_id = ANY(%s) GROUP BY 1, 2 ORDER BY 3 DESC",
                       ([r[0] for r in runs],)).fetchall()
    names = ("bill_run_id", "period_start", "period_end", "created_at", "bills", "corrections", "amount_due")
    return [dict(zip(names, r)) | {"held": [{"reason": h[1], "accounts": h[2]} for h in holds if h[0] == r[0]]} for r in runs]


BILL = ("bill_id", "account_id", "period_start", "period_end", "replaces", "detail", "total", "amount_due")


@app.get("/api/bill-runs/{run_id}/bills")
def bills(user: User, pg: Pg, run_id: int, q: Annotated[str, Field(max_length=50)] = ""):
    """The first 100 bills in a run whose account or meter number starts with q."""
    rows = pg.execute("""
        SELECT bill_id, account_id, detail->>'meter_id', detail->>'rate_class', detail->>'kwh', replaces, total::text, amount_due::text
        FROM bill WHERE bill_run_id = %s AND (starts_with(account_id, %s) OR starts_with(detail->>'meter_id', %s))
        ORDER BY account_id LIMIT 100""", (run_id, q.upper(), q.upper())).fetchall()
    return [dict(zip(("bill_id", "account_id", "meter_id", "rate_class", "kwh", "replaces", "total", "amount_due"), r)) for r in rows]


@app.get("/api/bill-runs/{run_id}/no-account")
def no_account(user: User, pg: Pg, ch: Ch, run_id: int):
    """Power used in the run's period while a meter had no account. Totals, and the 200 largest."""
    row = pg.execute("SELECT period_start, period_end, profile FROM bill_run WHERE bill_run_id = %s", (run_id,)).fetchone()
    if not row:
        raise HTTPException(404, "No such billing run")
    gaps = billing.without_account(pg, ch, *row)
    return {"meters": len({g["meter_id"] for g in gaps}), "kwh": str(sum(Decimal(g["kwh"]) for g in gaps)), "items": gaps[:200]}


@app.get("/api/bills/{bill_id}")
def bill(user: User, pg: Pg, bill_id: int):
    row = pg.execute(f"SELECT {', '.join(BILL)} FROM bill WHERE bill_id = %s", (bill_id,)).fetchone()
    if not row:
        raise HTTPException(404, "No such bill")
    replaced_by = pg.execute("SELECT bill_id FROM bill WHERE replaces = %s", (bill_id,)).fetchone()
    out = dict(zip(BILL, row))
    closed = pg.execute("SELECT active_to FROM account WHERE account_id = %s", (out["account_id"],)).fetchone()[0]
    return out | {"final": closed == out["period_end"], "total": str(out["total"]), "amount_due": str(out["amount_due"]), "replaced_by": replaced_by and replaced_by[0]}


def account_detail(pg, account):
    out = accounts.detail(pg, account)
    again = billing.periods_to_run_again(pg, out["meter_id"])
    return out | {"out_of_date": [{"first": first, "last": last} for first, last, _ in again]}


@app.get("/api/accounts")
def account_search(user: User, pg: Pg, q: Annotated[str, Field(max_length=50)] = ""):
    return accounts.search(pg, q.strip().upper())


@app.get("/api/accounts/{account}")
def account(user: User, pg: Pg, account: str):
    return account_detail(pg, account)


class Terms(BaseModel):
    account: str = Field(max_length=50)
    rate_class: str = Field(max_length=50)
    plan: str = Field(max_length=50)
    net_metering: bool = False
    first_day: date


class Opening(Terms):
    meter: str = Field(max_length=50)


class Move(BaseModel):
    last_day: date
    new: Terms | None = None


class Closing(BaseModel):
    last_day: date | None


class Change(BaseModel):
    received: date
    starts: date | None = None
    plan: str | None = Field(None, max_length=50)
    rate_class: str | None = Field(None, max_length=50)
    net_metering: bool | None = None


@app.post("/api/accounts")
def open_account(user: User, pg: Pg, body: Opening):
    return account_detail(pg, accounts.open_account(pg, user, **body.model_dump()))


@app.post("/api/accounts/{account}/move")
def move(user: User, pg: Pg, account: str, body: Move):
    accounts.move(pg, user, account, body.last_day, body.new and body.new.model_dump())
    return account_detail(pg, account)


@app.post("/api/accounts/{account}/close")
def close_account(user: User, pg: Pg, account: str, body: Closing):
    accounts.close(pg, user, account, body.last_day)
    return account_detail(pg, account)


@app.post("/api/accounts/{account}/changes")
def change_account(user: User, pg: Pg, account: str, body: Change):
    accounts.change(pg, user, account, **body.model_dump())
    return account_detail(pg, account)


@app.delete("/api/accounts/{account}/changes/{change_id}")
def cancel_change(user: User, pg: Pg, account: str, change_id: int):
    accounts.cancel_change(pg, user, account, change_id)
    return account_detail(pg, account)


@app.get("/api/plan-start/{received}")
def plan_start(user: User, received: date):
    """The latest a price plan choice can take to start, given when its notice arrived."""
    return {"starts": accounts.plan_start(received)}


DIST = Path(__file__).parent.parent / "web" / "dist"
if DIST.exists():
    app.mount("/", StaticFiles(directory=DIST, html=True))
