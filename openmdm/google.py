"""Sign in with Google, using OpenID Connect's authorization code flow with PKCE.

Only people added with the user command can get in. Google confirms who someone is, not whether they may use this system.
"""
import base64
import hashlib
import hmac
import json
import secrets
import time
from urllib.parse import urlencode

import httpx

from . import auth, db

AUTHORIZE = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN = "https://oauth2.googleapis.com/token"
MINUTES = 10   # to finish signing in


class Failed(Exception):
    """Sign-in didn't work. The code picks the message shown on the sign-in page."""


def settings():
    """The client ID and secret, or None if Google sign-in isn't set up."""
    client, secret = db.setting("GOOGLE_CLIENT_ID", ""), db.setting("GOOGLE_CLIENT_SECRET", "")
    return (client, secret) if client and secret else None


def return_url():
    return db.setting("MDM_URL", "http://localhost:8000").rstrip("/") + "/api/google/return"


def allow(pg, username, email):
    """Let the owner of a Google account sign in as this user."""
    with pg.transaction():
        pg.execute("INSERT INTO app_user (username, google_email) VALUES (%s, %s) ON CONFLICT (username) DO UPDATE "
                   "SET google_email = excluded.google_email, google_sub = NULL", (username, email.strip().lower()))
        pg.execute("DELETE FROM app_session WHERE username = %s", (username,))


def start(client):
    """Where to send the browser, and what it has to bring back."""
    state, nonce, verifier = (secrets.token_urlsafe(32) for _ in range(3))
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    query = {"client_id": client, "response_type": "code", "scope": "openid email", "redirect_uri": return_url(), "state": state,
             "nonce": nonce, "code_challenge": challenge, "code_challenge_method": "S256", "prompt": "select_account"}
    return f"{AUTHORIZE}?{urlencode(query)}", ".".join((state, nonce, verifier))


def finish(pg, client, secret, code, state, ticket):
    """Check Google's answer and start a session."""
    parts = (ticket or "").split(".")
    if len(parts) != 3 or not hmac.compare_digest(parts[0].encode(), (state or "").encode()):
        raise Failed("expired")
    if not code:
        raise Failed("cancelled")
    claims = _claims(client, secret, code, parts[2])
    if (claims.get("iss") not in ("https://accounts.google.com", "accounts.google.com") or claims.get("aud") != client
            or claims.get("nonce") != parts[1] or not claims.get("sub") or claims.get("exp", 0) < time.time()):
        raise Failed("google")
    return auth._start_session(pg, _user(pg, claims))


def _claims(client, secret, code, verifier):
    try:
        answer = httpx.post(TOKEN, timeout=10, data={"code": code, "client_id": client, "client_secret": secret, "redirect_uri": return_url(),
                                                     "grant_type": "authorization_code", "code_verifier": verifier})
        answer.raise_for_status()
        # This came straight from Google over HTTPS, so its signature doesn't need checking (OpenID Connect Core, 3.1.3.7).
        body = answer.json()["id_token"].split(".")[1]
        return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))
    except (httpx.HTTPError, ValueError, KeyError, IndexError):
        raise Failed("google") from None


def _user(pg, claims):
    row = pg.execute("SELECT username FROM app_user WHERE google_sub = %s", (claims["sub"],)).fetchone()
    if not row and claims.get("email_verified") in (True, "true"):
        row = pg.execute("UPDATE app_user SET google_sub = %s WHERE google_email = %s AND google_sub IS NULL RETURNING username",
                         (claims["sub"], claims.get("email", "").lower())).fetchone()
    if not row:
        raise Failed("unknown")
    return row[0]
