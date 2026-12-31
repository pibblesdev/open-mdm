import base64
import hashlib
import json
import time
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
from fastapi.testclient import TestClient

from openmdm import auth, google
from openmdm.api import app
from test_vee import mdm   # noqa: F401


@pytest.fixture
def login(mdm, monkeypatch):   # noqa: F811
    for name, value in {"MDM_DATABASE": mdm.pg.info.dbname, "GOOGLE_CLIENT_ID": "client", "GOOGLE_CLIENT_SECRET": "secret",
                        "MDM_URL": "http://localhost:8000"}.items():
        monkeypatch.setenv(name, value)
    google.allow(mdm.pg, "dana", "Dana@Example.com")

    def attempt(web=None, state=None, code="abc", status=200, **claims):
        """Go through a sign-in with a stand-in for Google, and return the browser and where it ended up."""
        web = web or TestClient(app, base_url="http://localhost:8000", follow_redirects=False)
        sent = {k: v[0] for k, v in parse_qs(urlsplit(web.get("/api/google").headers["location"]).query).items()}
        token = {"iss": "https://accounts.google.com", "aud": "client", "exp": time.time() + 60, "nonce": sent["nonce"],
                 "sub": "1", "email": "dana@example.com", "email_verified": True} | claims

        def exchange(url, data, timeout):
            assert url == google.TOKEN and data["client_secret"] == "secret" and data["redirect_uri"] == sent["redirect_uri"]
            assert base64.urlsafe_b64encode(hashlib.sha256(data["code_verifier"].encode()).digest()).decode().rstrip("=") == sent["code_challenge"]
            body = base64.urlsafe_b64encode(json.dumps(token).encode()).decode().rstrip("=")
            return httpx.Response(status, json={"id_token": f"x.{body}.x"}, request=httpx.Request("POST", url))
        monkeypatch.setattr(httpx, "post", exchange)
        back = web.get("/api/google/return", params={"code": code, "state": state or sent["state"]})
        return web, back.headers["location"]
    attempt.pg = mdm.pg
    return attempt


def who(web):
    answer = web.get("/api/session")
    return answer.json()["username"] if answer.status_code == 200 else None


def test_someone_with_access_gets_in_and_stays_linked_to_their_google_account(login):
    web, where = login()
    assert where == "/" and who(web) == "dana"
    web, where = login(email="new-address@example.com")       # same person, new email
    assert where == "/" and who(web) == "dana"
    web, where = login(sub="2")                               # someone else now has the old email
    assert where == "/?google=unknown" and who(web) is None
    google.allow(login.pg, "dana", "dana@example.com")        # until access is given again
    assert who(login(sub="2")[0]) == "dana"


@pytest.mark.parametrize("change, why", [
    ({"email": "stranger@example.com"}, "unknown"), ({"email_verified": False}, "unknown"), ({"aud": "another-app"}, "google"),
    ({"iss": "https://evil.example"}, "google"), ({"nonce": "old"}, "google"), ({"exp": 1}, "google"), ({"sub": ""}, "google"),
    ({"status": 400}, "google"), ({"state": "forged"}, "expired"), ({"state": "é"}, "expired"), ({"code": ""}, "cancelled")])
def test_everyone_else_is_turned_away(login, change, why):
    web, where = login(**change)
    assert where == f"/?google={why}" and who(web) is None


def test_an_answer_cannot_be_used_twice_or_in_another_browser(login):
    web, _ = login()
    assert "mdm_google" not in web.cookies
    assert web.get("/api/google/return?code=abc&state=x").headers["location"] == "/?google=expired"


def test_passwords_and_google_work_side_by_side(login, monkeypatch):
    web = TestClient(app)
    for password in ("", "anything"):                         # dana has no password
        assert web.post("/api/session", json={"username": "dana", "password": password}).status_code == 401
    auth.set_password(login.pg, "dana", "correct horse battery")
    assert web.post("/api/session", json={"username": "dana", "password": "correct horse battery"}).status_code == 200
    assert who(login()[0]) == "dana"
    assert web.get("/api/sign-in-options").json() == {"google": True}
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "")
    assert web.get("/api/sign-in-options").json() == {"google": False} and web.get("/api/google").status_code == 404
