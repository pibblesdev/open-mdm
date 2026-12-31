import json
from datetime import date, timedelta
from decimal import Decimal as D

import pytest

from openmdm import accounts as acc, billing, vee
from openmdm.review import Refused
from test_vee import DAY, FLAT, mdm, put   # noqa: F401

PRICES = json.loads((billing.TARIFFS / "ontario-rpp-2026-11.json").read_text())

# Festival Hydro's own worked bills, "Current OEB-Approved" column, from its 2027 rate application
# (EB-2026-0040, bill impacts). They use the electricity prices and rebate from before November 2026,
# and are rounded only at the end, where ours round every line, so allow a few cents.
OFFICIAL_PRICES = PRICES | {"tou": {"off": "0.0980", "mid": "0.1570", "on": "0.2030"}, "rebate": "0.235"}


def rates(rate_class, year=2026):
    return json.loads((billing.TARIFFS / f"festival-{rate_class}-{year}.json").read_text())


def calculate(tariff, prices, plan, use, summer=False, **k):
    """A whole month at one set of rates."""
    kw = use.pop("kw", D(0))
    return billing.calculate([part("2026-12-01", "2026-12-31", tariff, use, prices=prices, summer=summer)], plan, kw=kw, **k)


def part(start, end, tariff, used, sent=None, prices=PRICES, summer=False):
    a, b = date.fromisoformat(start), date.fromisoformat(end)
    return {"start": a, "end": b, "days": (b - a).days + 1, "summer": summer, "tariff": tariff, "prices": prices, "used": used, "sent": sent}


def find(lines, label):
    return [(x["quantity"], x["rate"], x["amount"], x.get("from"), x.get("to")) for x in lines if x["label"] == label]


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
    bill = calculate(tariff, OFFICIAL_PRICES, plan, use)
    assert abs(D(bill["subtotal"]) - D(subtotal)) <= D("0.03")
    assert abs(D(bill["total"]) - D(total)) <= D("0.03")


def test_tiers():
    t = rates("residential")
    electricity = lambda kwh, **k: [(x["quantity"], x["amount"]) for x in
                                    calculate(t, PRICES, "tiered", usage(kwh), **k)["lines"] if x["group"] == "electricity"]
    assert electricity(1000) == [("1000", "112.00")]
    assert electricity(1200) == [("1000", "112.00"), ("200", "26.40")]
    assert electricity(700, summer=True) == [("600", "67.20"), ("100", "13.20")]
    assert electricity(600, months=D("0.5")) == [("500", "56.00"), ("100", "13.20")]


def test_lines_always_add_up_to_the_total():
    bill = calculate(rates("residential"), PRICES, "tou", usage("712.345", "400.111", "150.117", "162.117"))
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


def test_a_bill_across_new_year_uses_each_years_rates():
    parts = [part("2026-12-15", "2026-12-31", rates("residential", 2026), usage(408, off=408)),
             part("2027-01-01", "2027-01-13", rates("residential", 2027), usage(312, off=312))]
    lines = billing.calculate(parts, "tou")["lines"]
    assert find(lines, "Service charge") == [("0.566667", "37.67", "21.35", "2026-12-15", "2026-12-31"),
                                             ("0.433333", "38.69", "16.77", "2027-01-01", "2027-01-13")]
    assert find(lines, "Low voltage service") == [("408", "0.0006", "0.24", "2026-12-15", "2026-12-31"),
                                                  ("312", "0.0005", "0.16", "2027-01-01", "2027-01-13")]
    # Unchanged rates stay on one line for the whole bill.
    assert find(lines, "Off-peak") == [("720", "0.091", "65.52", None, None)]
    assert find(lines, "Smart metering entity charge") == [("1", "0.42", "0.42", None, None)]


def test_demand_across_a_rate_change_is_the_periods_peak_shared_by_days():
    parts = [part("2026-12-17", "2026-12-31", rates("gs_50_4999", 2026), usage(1000, cost=100)),
             part("2027-01-01", "2027-01-15", rates("gs_50_4999", 2027), usage(3000, cost=600))]
    lines = billing.calculate(parts, "market", kw=D(80))["lines"]
    assert [x[:3] for x in find(lines, "Distribution")] == [("40", "3.4377", "137.51"), ("40", "3.5305", "141.22")]
    assert find(lines, "Market price, including losses") == [("4105.2", "0.175000", "718.41", None, None)]


def test_a_rate_change_does_not_change_the_tiers():
    """Uneven use must not cost more just because delivery rates changed partway."""
    split = [part("2026-12-17", "2026-12-31", rates("residential", 2026), usage(1100)), part("2027-01-01", "2027-01-15", rates("residential", 2027), usage(100))]
    lines = billing.calculate(split, "tiered")["lines"]
    assert [x[:3] for x in find(lines, "Tier 1") + find(lines, "Tier 2")] == [("1000", "0.112", "112.00"), ("200", "0.132", "26.40")]


def test_tier_limit_and_taxes_across_a_season_change():
    old = PRICES | {"rebate": "0.235", "tiered": PRICES["tiered"] | {"first": "0.120", "rest": "0.142"}}
    parts = [part("2026-10-17", "2026-10-31", rates("residential"), usage(600), prices=old, summer=True),
             part("2026-11-01", "2026-11-15", rates("residential"), usage(600))]
    bill = billing.calculate(parts, "tiered")
    # The limit is half of 600 plus half of 1000. Use was even, so each half gets 400.
    assert [x[:2] for x in find(bill["lines"], "Tier 1") + find(bill["lines"], "Tier 2")] == [("400", "0.120"), ("400", "0.112"), ("200", "0.142"), ("200", "0.132")]
    subtotal = D(bill["subtotal"])
    assert D("0.157") * subtotal < -D(bill["rebate"]) < D("0.235") * subtotal
    assert abs(D(bill["hst"]) - subtotal * D("0.13")) <= D("0.01")


def test_net_metering_follows_the_regulation():
    """O. Reg. 541/05, section 8. B: fixed charges. C: charges on use. D: value sent. E: opening balance."""
    bill = lambda off, sent, opening: billing.calculate(
        [part("2026-12-01", "2026-12-31", rates("residential"), usage(off, off=off), usage(sent, off=sent))], "tou", credit=D(opening))
    B, C, D_ = D("38.34"), D("12.31"), D("24.02")
    more_sent = bill(100, 200, 0)                          # D + E > C, so A = B and the rest carries forward
    assert D(more_sent["subtotal"]) == B
    assert (more_sent["net_metering"]["earned"], more_sent["net_metering"]["balance"]) == (str(D_), str(D_ - C))
    assert (more_sent["hst"], more_sent["rebate"], more_sent["total"]) == ("4.98", "-6.02", "37.30")
    less_sent = bill(100, 20, "5.00")                      # D + E <= C, so A = B + C - (D + E) and nothing is left
    assert D(less_sent["subtotal"]) == B + C - D("2.40") - 5 and D(less_sent["net_metering"]["balance"]) == 0
    assert bill(100, 0, 0)["subtotal"] == str(B + C)


def test_sent_power_earns_the_price_of_its_hour_but_never_demand_or_losses():
    two = [part("2026-12-17", "2026-12-31", rates("residential", 2026), usage(500, off=500), usage(30, off=10, mid=20)),
           part("2027-01-01", "2027-01-15", rates("residential", 2027), usage(500, off=500), usage(10, on=10))]
    earned = billing.calculate(two, "tou", credit=D(0))["net_metering"]["lines"]
    assert [x["amount"] for x in earned] == ["0.91", "2.92", "1.89", "0.87", "0.23"]   # 30 x 0.0291, then 10 x 0.0233
    big = billing.calculate([part("2026-12-01", "2026-12-31", rates("gs_50_4999"), usage(1000, cost=100), usage(100, cost=12))], "market", kw=D(60), credit=D(0))
    assert [x["amount"] for x in big["net_metering"]["lines"]] == ["12.00", "1.00"]    # 0.0047 + 0.0041 + 0.0006 + 0.0006 per kWh


def test_credit_ends_after_twelve_months():
    def close(end, since, balance="10", **k):
        detail = {"net_metering": {"balance": balance}}
        billing.close_credit(detail, end - 29 * DAY, end, since, **({"actual_reading": True, "final": False} | k))
        return detail["net_metering"]
    since = date(2026, 1, 1)
    assert close(date(2026, 12, 30), since) == {"balance": "10", "since": "2026-01-01"}
    assert close(date(2026, 12, 31), since) == {"balance": "0", "expired": "10", "since": None}
    assert close(date(2026, 12, 31), since, actual_reading=False)["balance"] == "10"   # only on an actual reading
    assert close(date(2026, 6, 30), since, final=True)["expired"] == "10"
    assert close(date(2026, 6, 30), since, balance="0") == {"balance": "0", "since": None}   # used up, so the clock restarts
    assert close(date(2026, 6, 30), None)["since"] == "2026-06-01"


START, END = date(2026, 12, 1), date(2026, 12, 28)


@pytest.fixture
def month(mdm):   # noqa: F811
    """Four weeks of flat 1 kWh hours for one residential account."""
    billing.load_tariffs(mdm.pg)
    mdm.pg.execute("INSERT INTO account VALUES ('A1', 'R1', 'residential', 'tou', '2026-01-01', NULL, false)")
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
    pg.execute("INSERT INTO account VALUES ('A2', 'R2', 'residential', 'tou', '2026-01-01', NULL, false)")
    pg.execute("UPDATE account SET plan = 'market' WHERE account_id = 'A1'")
    assert month.bill()["held"] == {"Market prices are missing for some hours": 1, "Some days have no reads": 1}
    pg.execute("UPDATE account SET plan = 'tou'")
    assert month.bill()["billed"] == 1
    assert billing.run(pg, month.ch, START, END - DAY)["held"]["Already billed for part of this period"] == 1
    with pytest.raises(SystemExit, match="prices cover 2026-10-15 to 2026-10-31"):
        billing.run(pg, month.ch, date(2026, 10, 15), date(2026, 11, 14))


def accounts(month, *rows):
    path = month.tmp / "accounts.csv"
    path.write_text("\n".join(["account,meter,rate_class,plan,active_from,active_to", *rows]))
    return acc.load_accounts(month.pg, path)


MOVED = ("A1,R1,residential,tou,2026-01-01,2026-12-14", "A2,R1,residential,tiered,2026-12-15,")


def test_a_move_splits_the_period_between_both_customers(month):
    accounts(month, *MOVED)
    assert month.bill()["billed"] == 2
    old, new = month.pg.execute("SELECT period_start, period_end, detail FROM bill ORDER BY account_id").fetchall()
    assert (old[0], old[1]) == (START, date(2026, 12, 14)) and (new[0], new[1]) == (date(2026, 12, 15), END)
    assert old[2]["kwh"] == new[2]["kwh"] == "336.000"
    for bill in (old, new):   # half the period each, so half the monthly charge, with no dates needed
        assert find(bill[2]["lines"], "Service charge") == [("0.5", "37.67", "18.84", None, None)]
    assert find(new[2]["lines"], "Tier 1")[0][0] == "336"
    assert month.ch.command("SELECT count() FROM bill_read") == 28
    assert billing.periods_to_run_again(month.pg) == []


def test_late_notice_of_a_move_corrects_the_bill(month):
    month.bill()
    [full] = month.pg.execute("SELECT total FROM bill").fetchone()
    accounts(month, *reversed(MOVED))   # the order in the file doesn't matter
    assert billing.periods_to_run_again(month.pg) == [(START, END, 2)]
    result = month.bill()
    assert (result["corrected"], result["billed"]) == (1, 1)
    first, last, total, due = month.pg.execute("SELECT period_start, period_end, total, amount_due FROM bill WHERE replaces IS NOT NULL").fetchone()
    assert (first, last) == (START, date(2026, 12, 14)) and due == total - full < 0
    assert billing.periods_to_run_again(month.pg) == [] and month.bill()["unchanged"] == 2


def test_a_bill_is_cancelled_if_the_account_had_already_closed(month):
    month.bill()
    accounts(month, "A1,R1,residential,tou,2026-01-01,2026-11-30")
    assert billing.periods_to_run_again(month.pg) == [(START, END, 1)]
    assert month.bill()["corrected"] == 1
    total, due, detail = month.pg.execute("SELECT total, amount_due, detail FROM bill WHERE replaces IS NOT NULL").fetchone()
    assert total == 0 and due == -month.pg.execute("SELECT total FROM bill WHERE replaces IS NULL").fetchone()[0] and detail["cancelled"]
    assert (month.bill()["corrected"], month.bill()["unchanged"]) == (0, 1)
    assert billing.periods_to_run_again(month.pg) == []
    accounts(month, "A1,R1,residential,tou,2026-01-01,")   # a mistake: put it back
    assert month.bill()["corrected"] == 1
    assert month.pg.execute("SELECT sum(amount_due) FROM bill").fetchone()[0] == -due


def test_two_accounts_cannot_have_a_meter_on_the_same_day(month):
    with pytest.raises(Refused, match="Another account has this meter"):
        accounts(month, "A1,R1,residential,tou,2026-01-01,2026-12-15", "A2,R1,residential,tou,2026-12-15,")
    assert month.pg.execute("SELECT count(*) FROM account").fetchone()[0] == 1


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


def test_net_metering_from_reads_to_the_next_bill(mdm):   # noqa: F811
    """Two short periods either side of New Year, then a corrected read in the first."""
    pg, first, second = mdm.pg, (date(2026, 12, 30), date(2026, 12, 31)), (date(2027, 1, 1), date(2027, 1, 2))
    billing.load_tariffs(pg)
    mdm.meters("R1,residential,60,100000,,KWH_DEL:KWH KWH_REC:KWH")
    pg.execute("INSERT INTO account VALUES ('A1', 'R1', 'residential', 'tou', '2026-01-01', NULL, false)")

    def day(d, sent, n):
        sun = [0.0] * 10 + [sent] * 4 + [0.0] * 10
        mdm.load(d, (FLAT, 24 * n, 24 * n + 24, "R1", "KWH_DEL", "KWH"), (sun, 1000 * n, 1000 * n + 4 * sent, "R1", "KWH_REC", "KWH"))
        vee.run(pg, mdm.ch, d)
    for n in range(4):
        day(first[0] + n * DAY, 8.0 if n < 2 else 0.0, n)
    net = lambda: [r[0] for r in pg.execute("SELECT detail->'net_metering' FROM bill ORDER BY bill_id")]

    assert billing.run(pg, mdm.ch, *first)["held"] == {"Sends power to the grid without a net metering agreement": 1}
    pg.execute("UPDATE account SET net_metering = true")
    assert billing.run(pg, mdm.ch, *first)["billed"] == 1
    # 10 to 11 a.m. is on-peak, 11 to 2 is mid-peak, on both days.
    assert [(x["label"], x["quantity"], x["amount"]) for x in net()[0]["lines"]] == [
        ("Mid-peak", "48", "7.01"), ("On-peak", "16", "3.02"), ("Delivery and regulatory charges per kWh", "64", "1.86")]
    carried = net()[0]["balance"]
    assert D(carried) > 0 and net()[0]["since"] == "2026-12-30"
    assert billing.run(pg, mdm.ch, *second)["billed"] == 1
    assert net()[1]["opening"] == carried and D(net()[1]["applied"]) > 0

    day(first[1], 9.0, 1)
    again = billing.run(pg, mdm.ch, *first)
    assert (again["corrected"], again["next_bills_to_run_again"], again["starting"]) == (1, 1, "2027-01-01")
    assert billing.run(pg, mdm.ch, *second)["corrected"] == 1
    assert net()[3]["opening"] == net()[2]["balance"] != carried
    assert "next_bills_to_run_again" not in billing.run(pg, mdm.ch, *first)
    later = (date(2027, 1, 4), date(2027, 1, 5))
    for n in (4, 5, 6):
        day(first[0] + n * DAY, 0.0, n)
    assert billing.run(pg, mdm.ch, *later)["held"] == {"The period before this one must be billed first": 1}


def test_bills_over_the_web(month, monkeypatch):
    from fastapi.testclient import TestClient
    from openmdm import auth
    from openmdm.api import app
    monkeypatch.setenv("MDM_DATABASE", month.pg.info.dbname)
    month.bill()
    auth.set_password(month.pg, "dana", "correct horse battery")
    web = TestClient(app)
    for path in ("/api/bill-runs", "/api/bill-runs/1/bills", "/api/bill-runs/1/no-account", "/api/bills/1"):
        assert web.get(path).status_code == 401
    web.post("/api/session", json={"username": "dana", "password": "correct horse battery"})
    [run] = web.get("/api/bill-runs").json()
    assert run["bills"] == 1 and run["held"] == []
    [row] = web.get(f"/api/bill-runs/{run['bill_run_id']}/bills?q=r1").json()
    assert web.get(f"/api/bill-runs/{run['bill_run_id']}/bills?q=zz").json() == []
    bill = web.get(f"/api/bills/{row['bill_id']}").json()
    assert bill["total"] == row["total"] == run["amount_due"] and bill["replaced_by"] is None and not bill["final"]
    assert web.get("/api/bills/999").status_code == 404
    assert web.get("/api/bill-runs/1/no-account").json() == {"meters": 0, "kwh": "0", "items": []}


def test_a_plan_change_waits_ten_business_days():
    # Monday 7 December: the tenth business day, counting that one, is Friday the 18th.
    assert acc.plan_start(date(2026, 12, 7)) == date(2026, 12, 19)
    # Monday 21 December: skips weekends, Christmas and New Year's Day. Boxing Day is a Saturday and doesn't move.
    assert acc.plan_start(date(2026, 12, 21)) == date(2027, 1, 6)
    weekdays_off = lambda y: [d for d in (date(y, 1, 1) + n * DAY for n in range(365)) if d.weekday() < 5 and not acc.is_business_day(d)]
    assert weekdays_off(2027) == [date(2027, *x) for x in [
        (1, 1), (2, 15), (3, 26), (3, 29), (5, 24), (7, 1), (8, 2), (9, 6), (10, 11), (11, 11), (12, 27)]]
    assert date(2022, 12, 27) in weekdays_off(2022) and date(2023, 1, 2) in weekdays_off(2023)   # Christmas, then New Year's Day, on a Sunday
    assert acc.plan_start(date(2026, 12, 5)) == date(2026, 12, 19)   # a Saturday counts from Monday


def changes(month, *rows, columns="account,received,plan,starts"):
    path = month.tmp / "changes.csv"
    path.write_text("\n".join([columns, *rows]))
    return acc.load_changes(month.pg, path)


FIRST, SECOND = (START, date(2026, 12, 14)), (date(2026, 12, 15), END)


def current(month, field):
    return [r[0] for r in month.pg.execute(f"SELECT detail->>'{field}' FROM bill b WHERE {billing.CURRENT} ORDER BY period_start")]


def test_a_plan_change_starts_with_a_billing_period_and_leaves_older_bills_alone(month):
    billing.run(month.pg, month.ch, *FIRST)
    assert changes(month, "A1,2026-11-30,ulo,") == [("A1", date(2026, 12, 12))]   # too late for the first period
    billing.run(month.pg, month.ch, *SECOND)
    assert current(month, "plan") == ["tou", "ulo"]
    assert billing.run(month.pg, month.ch, *FIRST)["unchanged"] == 1 and billing.periods_to_run_again(month.pg) == []
    # The same notice, processed sooner: the first period now needs correcting.
    changes(month, "A1,2026-11-30,ulo,2026-12-01")
    assert billing.periods_to_run_again(month.pg) == [(*FIRST, 1)] == billing.periods_to_run_again(month.pg, "R1")
    assert billing.periods_to_run_again(month.pg, "R2") == []
    assert billing.run(month.pg, month.ch, *FIRST)["corrected"] == 1 and current(month, "plan") == ["ulo", "ulo"]
    changes(month, "A1,2026-12-01,tiered,2026-12-15")   # a newer choice wins
    assert billing.periods_to_run_again(month.pg) == [(*SECOND, 1)]


def test_a_new_rate_class_and_net_metering_leave_older_bills_alone(month):
    billing.run(month.pg, month.ch, *FIRST)
    changes(month, "A1,2026-11-14,2026-12-15,gs_lt_50,tiered,", "A1,2026-12-01,2026-12-15,,,yes", columns="account,received,starts,rate_class,plan,net_metering")
    billing.run(month.pg, month.ch, *SECOND)
    assert current(month, "rate_class") == ["residential", "gs_lt_50"] and current(month, "plan") == ["tou", "tiered"]
    assert [bool(x) for x in current(month, "net_metering")] == [False, True]
    assert billing.run(month.pg, month.ch, *FIRST)["unchanged"] == 1 and billing.periods_to_run_again(month.pg) == []
    # Cancelling the class change takes its plan with it.
    [change] = [c for c in acc.detail(month.pg, "A1")["changes"] if c["field"] == "rate_class"]
    acc.cancel_change(month.pg, "dana", "A1", change["change_id"])
    assert billing.periods_to_run_again(month.pg) == [(*SECOND, 1)]
    billing.run(month.pg, month.ch, *SECOND)
    assert current(month, "rate_class") == ["residential"] * 2 and current(month, "plan") == ["tou"] * 2


def test_changes_that_make_no_sense_are_refused(month):
    pg, day = month.pg, date(2026, 12, 1)
    for row, why in (("A9,2026-12-01,ulo,", "No such account"), ("A1,2026-12-01,cheap,", "can't choose"), ("A1,2026-12-01,market,", "can't choose"),
                     ("A1,2026-12-01,ulo,2026-11-30", "before the notice"), ("A1,2026-12-01,,", "Choose what")):
        with pytest.raises(Refused, match=why):
            changes(month, "A1,2026-11-02,tiered,", row)   # the good row isn't saved either
    for values, why in (({"rate_class": "gs_lt_50"}, "start date"), ({"rate_class": "gs_lt_50", "starts": day}, "Give the price plan"),
                        ({"rate_class": "prices", "plan": "tou", "starts": day}, "Unknown rate class"), ({"net_metering": True}, "start date")):
        with pytest.raises(Refused, match=why):
            acc.change(pg, "dana", "A1", day, **values)
    month.bill()
    for row in ("A1,R1,residential,ulo,2026-01-01,", "A1,R1,gs_lt_50,tou,2026-01-01,"):
        with pytest.raises(Refused, match="rewrite bills"):
            accounts(month, row)
    assert pg.execute("SELECT count(*) FROM account_change").fetchone()[0] == 0
    acc.change(pg, "dana", "A1", day, day, rate_class="gs_50_4999", plan="market")
    with pytest.raises(Refused, match="market prices"):
        acc.change(pg, "dana", "A1", date(2026, 12, 2), plan="tou")


def test_power_used_with_no_account(month):
    accounts(month, "A1,R1,residential,tou,2026-01-01,2026-12-10", "A2,R1,residential,tou,2026-12-14,2026-12-20")
    gap = lambda first, last, kwh, unread, before: {"meter_id": "R1", "first": date(2026, 12, first), "last": date(2026, 12, last), "kwh": kwh,
                                                    "days_without_reads": unread, "previous_account": before}
    assert billing.without_account(month.pg, month.ch, START, END) == [gap(21, 28, "192.000", 0, "A2"), gap(11, 13, "72.000", 0, "A1")]
    # Reads that need review aren't counted as used, but the days are still listed.
    month.load(date(2026, 12, 12), (put(FLAT, h5=12.0), 264, 299))
    vee.run(month.pg, month.ch, date(2026, 12, 12))
    assert billing.without_account(month.pg, month.ch, START, date(2026, 12, 20)) == [gap(11, 13, "48.000", 1, "A1")]
    accounts(month, "A2,R1,residential,tou,2026-12-11,")
    assert billing.without_account(month.pg, month.ch, START, END) == []


def test_accounts_over_the_web(month, monkeypatch):
    from fastapi.testclient import TestClient
    from openmdm import auth
    from openmdm.api import app
    monkeypatch.setenv("MDM_DATABASE", month.pg.info.dbname)
    month.bill()
    auth.set_password(month.pg, "dana", "correct horse battery")
    web = TestClient(app)
    new = {"account": "a2", "rate_class": "residential", "plan": "ulo", "first_day": "2026-12-15"}
    for method, path in (("GET", "/api/accounts"), ("GET", "/api/accounts/A1"), ("POST", "/api/accounts"), ("POST", "/api/accounts/A1/move"),
                         ("POST", "/api/accounts/A1/close"), ("POST", "/api/accounts/A1/changes"), ("DELETE", "/api/accounts/A1/changes/1"), ("GET", "/api/plan-start/2026-12-07")):
        assert web.request(method, path, json={}).status_code == 401
    web.post("/api/session", json={"username": "dana", "password": "correct horse battery"})
    assert [a["account_id"] for a in web.get("/api/accounts?q=r1").json()] == ["A1"] and web.get("/api/accounts?q=zz").json() == []
    assert web.get("/api/plan-start/2026-12-07").json() == {"starts": "2026-12-19"}

    # A move that clashes changes nothing at all.
    assert web.post("/api/accounts/A1/move", json={"last_day": "2026-12-15", "new": new}).status_code == 409
    assert web.get("/api/accounts/A1").json()["active_to"] is None and web.get("/api/accounts/A2").status_code == 404
    old = web.post("/api/accounts/A1/move", json={"last_day": "2026-12-14", "new": new}).json()
    assert old["active_to"] == "2026-12-14" and [a["account_id"] for a in old["on_meter"]] == ["A2", "A1"]
    assert old["out_of_date"] == [{"first": str(START), "last": str(END)}]
    assert (old["log"][0]["author"], old["log"][0]["entry"]) == ("dana", "Closed on 2026-12-14")
    month.bill()
    assert web.get("/api/accounts/A1").json()["out_of_date"] == []
    assert web.post("/api/accounts/A1/close", json={"last_day": None}).status_code == 409   # someone else lives there now
    assert web.post("/api/accounts/A1/close", json={"last_day": "2025-12-31"}).status_code == 422
    assert web.post("/api/accounts", json=new | {"meter": "R1"}).status_code == 409

    a2 = web.post("/api/accounts/A2/changes", json={"received": "2026-12-20", "plan": "tiered"}).json()
    [change] = a2["changes"]
    assert (change["value"], change["starts_on"]) == ("tiered", "2027-01-06")
    a2 = web.delete(f"/api/accounts/A2/changes/{change['change_id']}").json()
    assert a2["changes"] == [] and len(a2["log"]) == 3
    assert web.delete(f"/api/accounts/A2/changes/{change['change_id']}").status_code == 404
