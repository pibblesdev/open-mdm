import pytest
from fastapi.testclient import TestClient

from openmdm import auth, vee
from openmdm.api import app
from test_vee import D, DAY, FLAT, mdm, put   # noqa: F401

URL = f"/api/reads/{D}/R1/KWH_DEL"


@pytest.fixture
def web(mdm, monkeypatch):   # noqa: F811
    monkeypatch.setenv("MDM_DATABASE", mdm.pg.info.dbname)
    auth.set_password(mdm.pg, "dana", "correct horse battery")
    client = TestClient(app)
    client.mdm = mdm
    assert client.post("/api/session", json={"username": "dana", "password": "correct horse battery"}).status_code == 200
    return client


def spike(web):
    """A 12 kWh spike that the register agrees with, so it is held for review."""
    web.mdm.load(D, (put(FLAT, h5=12.0), 1000, 1035))
    web.mdm.vee()
    return web.get(URL).json()


def send(web, read, values, **extra):
    body = {"run_id": read["run_id"], "values": [None if v is None else str(v) for v in values], "reason": "checked"}
    return web.post(URL, json=body | extra)


def test_everything_needs_a_session(web):
    stranger = TestClient(app)
    for path in ("/api/session", "/api/queue", URL):
        assert stranger.get(path).status_code == 401
    assert stranger.post(URL, json={"run_id": 1, "values": [], "reason": "x"}).status_code == 401
    for name in ("dana", "nobody"):
        assert stranger.post("/api/session", json={"username": name, "password": "wrong"}).status_code == 401
    token = web.cookies["mdm_session"]
    web.delete("/api/session")
    assert TestClient(app, cookies={"mdm_session": token}).get("/api/queue").status_code == 401


def test_accepting_a_read_verifies_it_and_clears_the_queue(web):
    read = spike(web)
    [item] = web.get("/api/queue").json()["items"]
    assert (item["meter_id"], item["held"], item["fail_bits"]) == ("R1", 1, 1)
    assert send(web, read, read["values"]).status_code == 200
    assert web.get("/api/queue").json()["items"] == []
    vals, status, method, _ = web.mdm.block()
    assert vals[5] == 12.0 and set(status) == {"VAL"} and method[5] == "VER"
    history = web.get(URL).json()["history"]
    assert [(h["author"], h["reason"], h["held"]) for h in history] == [("dana", "checked", 0), ("", "", 1)]


def test_edits_must_match_the_register_or_be_confirmed(web):
    read = spike(web)
    refused = send(web, read, FLAT)
    assert refused.status_code == 422 and "register" in refused.json()["detail"]
    assert send(web, read, FLAT, allow_mismatch=True).status_code == 200
    vals, status, method, _ = web.mdm.block()
    assert vals == FLAT and status[5] == "EST" and method[5] == "EDT"


@pytest.mark.parametrize("bad", [None, "-1", "NaN", "Infinity", "abc", "1.2345", "1e30"])
def test_bad_values_are_refused(web, bad):
    read = spike(web)
    assert send(web, read, put(FLAT, h5=bad), allow_mismatch=True).status_code == 422


def test_reason_is_required_and_stale_decisions_are_refused(web):
    read = spike(web)
    assert send(web, read, read["values"], reason="  ").status_code == 422
    assert send(web, read, read["values"]).status_code == 200
    assert send(web, read, read["values"]).status_code == 409


def test_vee_rerun_keeps_a_decision_until_a_new_file_arrives(web):
    read = spike(web)
    send(web, read, read["values"])
    assert web.mdm.vee()[2][5] == "VER"
    web.mdm.load(D, (FLAT, 1000, 1024))
    assert web.mdm.vee() == (FLAT, ["VAL"] * 24, [""] * 24, [0] * 24)


def test_typical_day_uses_same_weekdays(web):
    web.mdm.load(D - 7 * DAY, ([2.0] * 24, 0, 48))
    web.mdm.load(D - DAY, (FLAT, 976, 1000))
    for d in (D - 7 * DAY, D - DAY):
        vee.run(web.mdm.pg, web.mdm.ch, d)
    assert spike(web)["typical"] == [2.0] * 24
