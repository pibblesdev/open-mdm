import json
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from openmdm import billing, vee
from test_vee import DAY, FLAT, mdm, put   # noqa: F401

PRICES = json.loads((billing.TARIFFS / "ontario-rpp-2026-11.json").read_text())

# Festival Hydro's own worked bills, "Current OEB-Approved" column, from its 2027 rate application
# (EB-2026-0040, bill impacts). They use the electricity prices and rebate from before November 2026,
# and are rounded only at the end, where ours round every line, so allow a few cents.
OFFICIAL_PRICES = PRICES | {"tou": {"off": "0.0980", "mid": "0.1570", "on": "0.2030"}, "rebate": "0.235"}


def rates(rate_class, year=2026):
    return json.loads((billing.TARIFFS / f"festival-{rate_class}-{year}.json").read_text())


def usage(kwh, off=0, mid=0, on=0, kw=0, cost=0):
    return {k: D(v) for k, v in {"kwh": kwh, "tou_off": off, "tou_mid": mid, "tou_on": on, "ulo_night": 0, "ulo_off": 0,
                                 "ulo_mid": 0, "ulo_on": 0, "kw": kw, "market_cost": cost}.items()}


@pytest.mark.parametrize("rate_class, plan, use, subtotal, total", [
    ("residential", "tou", usage(750, 480, 135, 135), "158.79", "142.12"),
    ("gs_lt_50", "tou", usage(2000, 1280, 360, 360), "394.07", "352.70"),
    ("gs_50_4999", "market", usage(51100, kw=100, cost=D(51100) * D("0.1197")), "7635.86", "8628.52"),
])
def test_matches_the_utilitys_own_worked_bills(rate_class, plan, use, subtotal, total):
    tariff = rates(rate_class)
    if rate_class == "gs_50_4999":   # the utility's example leaves transmission out for this class
        tariff["charges"] = [c for c in tariff["charges"] if not c["label"].startswith("Transmission")]
    bill = billing.calculate(tariff, OFFICIAL_PRICES, plan, use)
    assert abs(D(bill["subtotal"]) - D(subtotal)) <= D("0.03")
    assert abs(D(bill["total"]) - D(total)) <= D("0.03")


def test_tiers():
    t = rates("residential")
    electricity = lambda kwh, **k: [(x["quantity"], x["amount"]) for x in
                                    billing.calculate(t, PRICES, "tiered", usage(kwh), **k)["lines"] if x["group"] == "electricity"]
    assert electricity(1000) == [("1000", "112.00")]
    assert electricity(1200) == [("1000", "112.00"), ("200", "26.40")]
    assert electricity(700, summer=True) == [("600", "67.20"), ("100", "13.20")]
    assert electricity(600, months=D("0.5")) == [("500", "56.00"), ("100", "13.20")]


def test_lines_always_add_up_to_the_total():
    bill = billing.calculate(rates("residential"), PRICES, "tou", usage("712.345", "400.111", "150.117", "162.117"))
    assert sum(D(x["amount"]) for x in bill["lines"]) == D(bill["subtotal"])
    assert D(bill["subtotal"]) + D(bill["hst"]) + D(bill["rebate"]) == D(bill["total"])
    assert not any("Global adjustment" in x["label"] for x in bill["lines"])   # only for customers paying market prices


def test_price_holidays_match_the_published_schedule():
    assert billing.price_holidays(2026) == {date(2026, *x) for x in [
        (1, 1), (2, 16), (4, 3), (5, 18), (7, 1), (8, 3), (9, 7), (10, 12), (12, 25), (12, 28)]}
    assert billing.price_holidays(2027) == {date(2027, *x) for x in [
        (1, 1), (2, 15), (3, 26), (5, 24), (7, 1), (8, 2), (9, 6), (10, 11), (12, 27), (12, 28)]}


def test_price_periods():
    tou, ulo = billing.periods_for(date(2026, 12, 2))   # winter Wednesday
    assert tou == ["off"] * 7 + ["on"] * 4 + ["mid"] * 6 + ["on"] * 2 + ["off"] * 5
    assert ulo == ["night"] * 7 + ["mid"] * 9 + ["on"] * 5 + ["mid"] * 2 + ["night"]
    # In summer clocks are an hour ahead of the read day, so 7 a.m. is the seventh hour, not the eighth.
    tou, _ = billing.periods_for(date(2026, 7, 8))
    assert tou == ["off"] * 6 + ["mid"] * 4 + ["on"] * 6 + ["mid"] * 2 + ["off"] * 6
    for d in (date(2026, 12, 5), date(2026, 12, 25), date(2026, 12, 28)):
        tou, ulo = billing.periods_for(d)
        assert set(tou) == {"off"} and set(ulo) == {"night", "off"}


def test_billing_months():
    assert billing.billing_months(date(2026, 2, 1), date(2026, 2, 28)) == 1
    assert billing.billing_months(date(2026, 11, 28), date(2026, 12, 27)) == 1
    assert billing.billing_months(date(2026, 12, 1), date(2026, 12, 15)) == D("0.5")


START, END = date(2026, 12, 1), date(2026, 12, 28)


@pytest.fixture
def month(mdm):   # noqa: F811
    """Four weeks of flat 1 kWh hours for one residential account."""
    billing.load_tariffs(mdm.pg)
    mdm.pg.execute("INSERT INTO account VALUES ('A1', 'R1', 'residential', 'tou', '2026-01-01', NULL)")
    for i in range(28):
        mdm.load(START + i * DAY, (FLAT, 24 * i, 24 * i + 24))
    for i in range(28):
        vee.run(mdm.pg, mdm.ch, START + i * DAY)
    mdm.bill = lambda: billing.run(mdm.pg, mdm.ch, START, END)
    return mdm


def test_bill_then_correct_it(month):
    result = month.bill()
    assert (result["billed"], result["held"]) == (1, {})
    detail, total = month.pg.execute("SELECT detail, total FROM bill").fetchone()
    electricity = {x["label"]: D(x["quantity"]) for x in detail["lines"] if x["group"] == "electricity"}
    # 18 working days with 6 mid and 6 on-peak hours (25 and 28 December are holidays).
    assert electricity == {"Off-peak": 672 - 216, "Mid-peak": 108, "On-peak": 108}
    assert month.ch.command("SELECT count() FROM bill_read") == 28
    assert month.bill()["unchanged"] == 1

    month.load(START, ([2.0] * 24, 0, 48))
    vee.run(month.pg, month.ch, START)
    assert month.bill()["corrected"] == 1
    old, new = month.pg.execute("SELECT total, amount_due, replaces, bill_id FROM bill ORDER BY bill_id").fetchall()
    assert new[2] == old[3] and new[1] == new[0] - old[0] > 0 and old[0] == total


def test_reads_under_review_hold_the_bill(month):
    month.load(START + 27 * DAY, (put(FLAT, h5=12.0), 648, 683))
    vee.run(month.pg, month.ch, END)
    assert month.bill()["held"] == {"Reads still need review": 1}
    assert month.pg.execute("SELECT count(*) FROM bill").fetchone()[0] == 0


def test_other_reasons_to_hold(month):
    pg = month.pg
    month.meters("R2,residential,60,100000,,KWH_DEL:KWH")
    pg.execute("INSERT INTO account VALUES ('A2', 'R2', 'residential', 'tou', '2026-01-01', NULL)")
    pg.execute("UPDATE account SET plan = 'market' WHERE account_id = 'A1'")
    assert month.bill()["held"] == {"Market prices are missing for some hours": 1, "Some days have no reads": 1}
    pg.execute("UPDATE account SET plan = 'tou', active_from = '2026-12-05' WHERE account_id = 'A1'")
    assert month.bill()["held"]["Account opened or closed during the period"] == 1
    pg.execute("UPDATE account SET active_from = '2026-01-01'")
    assert month.bill()["billed"] == 1
    assert billing.run(pg, month.ch, START, END - DAY)["held"]["Already billed for part of this period"] == 1
    with pytest.raises(SystemExit, match="prices"):
        billing.run(pg, month.ch, date(2026, 10, 15), date(2026, 11, 14))


def test_market_price_is_weighted_by_hour(month):
    month.pg.execute("UPDATE account SET plan = 'market', rate_class = 'gs_50_4999'")
    with month.pg.cursor() as cur:
        cur.executemany("INSERT INTO market_price VALUES (%s, %s, %s)",
                        [(START + d * DAY, h, "0.2" if h < 12 else "0.1") for d in range(28) for h in range(24)])
    assert month.bill()["billed"] == 1
    detail = month.pg.execute("SELECT detail FROM bill").fetchone()[0]
    line = next(x for x in detail["lines"] if x["group"] == "electricity")
    assert D(line["amount"]) == billing.cents(D(672) * D("0.15") * D("1.0263")) and D(line["rate"]) == D("0.15")
    assert D(detail["kw"]) == 1 and D(detail["rebate"]) == 0


def test_bills_over_the_web(month, monkeypatch):
    from fastapi.testclient import TestClient
    from openmdm import auth
    from openmdm.api import app
    monkeypatch.setenv("MDM_DATABASE", month.pg.info.dbname)
    month.bill()
    auth.set_password(month.pg, "dana", "correct horse battery")
    web = TestClient(app)
    for path in ("/api/bill-runs", "/api/bill-runs/1/bills", "/api/bills/1"):
        assert web.get(path).status_code == 401
    web.post("/api/session", json={"username": "dana", "password": "correct horse battery"})
    [run] = web.get("/api/bill-runs").json()
    assert run["bills"] == 1 and run["held"] == []
    [row] = web.get(f"/api/bill-runs/{run['bill_run_id']}/bills?q=r1").json()
    assert web.get(f"/api/bill-runs/{run['bill_run_id']}/bills?q=zz").json() == []
    bill = web.get(f"/api/bills/{row['bill_id']}").json()
    assert bill["total"] == row["total"] == run["amount_due"] and bill["replaced_by"] is None
    assert web.get("/api/bills/999").status_code == 404
