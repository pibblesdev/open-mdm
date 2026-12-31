"""Turn validated reads into bills.

`calculate` is plain arithmetic on exact decimals. `run` gathers each account's
usage in one query, then calculates. An account that can't be billed correctly is
held with a reason, never estimated or guessed.
"""
import calendar
import json
from datetime import date, datetime, timedelta, timezone
from decimal import ROUND_HALF_UP, Decimal
from pathlib import Path
from zoneinfo import ZoneInfo

from .db import exclusive
from .vee import DAY, holidays

TARIFFS = Path(__file__).parent / "tariffs"
LOCAL, READ_DAY = ZoneInfo("America/Toronto"), timezone(timedelta(hours=-5))
TOU, ULO = ("off", "mid", "on"), ("night", "off", "mid", "on")
NAMES = {"off": "Off-peak", "mid": "Mid-peak", "on": "On-peak", "night": "Ultra-low overnight"}
CENT = Decimal("0.01")


def cents(x):
    return x.quantize(CENT, ROUND_HALF_UP)


# ---- Prices by hour ---------------------------------------------------------

def price_holidays(year):
    """Days with holiday prices. One that falls on a weekend moves to the next free weekday."""
    first = date(year, 8, 1)
    civic = first + timedelta(days=-first.weekday() % 7)
    out = set()
    for d in sorted(holidays(year) | {civic}):
        while d.weekday() >= 5 or d in out:
            d += DAY
        out.add(d)
    return out


def is_summer(d):
    return 5 <= d.month <= 10


def periods_for(d):
    """TOU and ULO period for each hour of a read day. Reads are UTC-5; prices follow local time."""
    tou, ulo = [], []
    for hour in range(24):
        t = datetime(d.year, d.month, d.day, hour, tzinfo=READ_DAY).astimezone(LOCAL)
        h, free = t.hour, t.weekday() >= 5 or t.date() in price_holidays(t.year)
        if free or h >= 19 or h < 7:
            tou.append("off")
        else:
            tou.append("on" if (11 <= h < 17) == is_summer(t) else "mid")
        if h >= 23 or h < 7:
            ulo.append("night")
        else:
            ulo.append("off" if free else "on" if 16 <= h < 21 else "mid")
    return tou, ulo


# ---- One bill ---------------------------------------------------------------

def billing_months(start, end):
    """A calendar month, or 28 to 33 days, is one month. Anything else is prorated by 30 days."""
    days = (end - start).days + 1
    whole = start.day == 1 and end == start.replace(day=calendar.monthrange(start.year, start.month)[1])
    return Decimal(1) if whole or 28 <= days <= 33 else Decimal(days) / 30


def calculate(tariff, prices, plan, usage, months=Decimal(1), summer=False):
    """usage holds Decimals: kwh, kw, market_cost, and kWh per period as tou_* and ulo_*."""
    kwh, loss = usage["kwh"], Decimal(tariff["loss_factor"])
    lines = []

    def add(group, label, quantity, unit, rate):
        amount = cents(quantity * rate)
        if amount:
            lines.append({"group": group, "label": label, "quantity": str(quantity.normalize() + 0), "unit": unit,
                          "rate": str(rate), "amount": str(amount)})
        return amount

    if plan == "tiered":
        limits = prices["tiered"]["threshold_kwh"]["residential" if tariff["rate_class"] == "residential" else "other"]
        limit = limits["summer" if summer else "winter"] * months
        first = min(kwh, limit)
        parts = [("Tier 1", first, prices["tiered"]["first"]), ("Tier 2", kwh - first, prices["tiered"]["rest"])]
    elif plan in ("tou", "ulo"):
        parts = [(NAMES[p], usage[f"{plan}_{p}"], prices[plan][p]) for p in (TOU if plan == "tou" else ULO)]
    else:
        parts = []
    commodity = sum((add("electricity", name, q, "kWh", Decimal(rate)) for name, q, rate in parts), Decimal(0))
    if plan == "market":
        # The hourly price already varies, so show the average the customer paid.
        amount = cents(usage["market_cost"] * loss)
        average = (usage["market_cost"] / kwh).quantize(Decimal("0.000001")) if kwh else Decimal(0)
        lines.append({"group": "electricity", "label": "Market price, including losses", "quantity": str((kwh * loss).normalize() + 0),
                      "unit": "kWh", "rate": str(average), "amount": str(amount)})
    else:
        add("delivery", "Line losses", commodity, "$", loss - 1)

    basis = {"month": (months, "month"), "kwh": (kwh, "kWh"), "kwh_loss": (kwh * loss, "kWh"), "kw": (usage["kw"] * months, "kW")}
    for c in tariff["charges"]:
        if c.get("only", plan) == plan:
            add(c["group"], c["label"], *basis[c["basis"]], Decimal(c["rate"]))

    subtotal = sum((Decimal(x["amount"]) for x in lines), Decimal(0))
    hst = cents(subtotal * Decimal(prices["hst"]))
    rebate = -cents(subtotal * Decimal(prices["rebate"])) if tariff["rebate"] else Decimal(0)
    return {"lines": lines, "subtotal": str(subtotal), "hst": str(hst), "rebate": str(rebate), "total": str(subtotal + hst + rebate)}


# ---- A billing run ----------------------------------------------------------

USAGE = """
WITH
  per_version AS (
    SELECT read_date, meter_id, channel, run_id, vals, interval_min,
           NOT arrayExists(s -> s NOT IN ('VAL', 'EST'), status) AS billable,
           arrayMap(i -> intDiv((i - 1) * interval_min, 60) + 1, range(1, length(vals) + 1)) AS hours
    FROM vee_block
    WHERE profile = {profile:String} AND read_date BETWEEN {a:Date} AND {b:Date} AND channel IN ('KWH_DEL', 'KWH_REC')
  ),
  per_day AS (
    SELECT read_date, meter_id, channel,
           argMax((billable, arraySum(arrayMap(v -> ifNull(v, 0), vals)),
                   ifNull(arrayMax(vals), 0) * 60 / interval_min,
                   arrayMap(k -> arraySum(arrayMap((v, h) -> if(p.tou[h] = k, ifNull(v, 0), 0), vals, hours)), range(1, 4)),
                   arrayMap(k -> arraySum(arrayMap((v, h) -> if(p.ulo[h] = k, ifNull(v, 0), 0), vals, hours)), range(1, 5)),
                   arraySum(arrayMap((v, h) -> toDecimal128(ifNull(v, 0), 3) * p.price[h], vals, hours))), run_id) AS x
    FROM per_version AS v INNER JOIN price_hours AS p ON p.read_date = v.read_date
    GROUP BY read_date, meter_id, channel
  )
SELECT meter_id, sumIf(x.2, channel = 'KWH_REC') > 0 AS sends_power,
       countIf(channel = 'KWH_DEL') AS days, countIf(NOT x.1) AS unfinished,
       sumIf(x.2, channel = 'KWH_DEL') AS kwh, maxIf(x.3, channel = 'KWH_DEL') AS kw,
       sumForEachIf(x.4, channel = 'KWH_DEL') AS tou, sumForEachIf(x.5, channel = 'KWH_DEL') AS ulo,
       sumIf(x.6, channel = 'KWH_DEL') AS market_cost
FROM per_day GROUP BY meter_id
"""


def load_tariffs(pg):
    for path in sorted(TARIFFS.glob("*.json")):
        t = json.loads(path.read_text())
        key = (t["code"], t["effective_from"])
        pg.execute("INSERT INTO tariff VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                   (t["code"], t["rate_class"], t["effective_from"], t["effective_to"], json.dumps(t)))
        if pg.execute("SELECT params FROM tariff WHERE code = %s AND effective_from = %s", key).fetchone()[0] != t:
            raise SystemExit(f"{path.name} changed after it was loaded. Rates in use can't be edited; add a new version.")


def _rates(pg, start, end):
    """Rates in force for the whole period, by class. A period that crosses a change finds none."""
    out = {}
    for rate_class, params in pg.execute("SELECT rate_class, params FROM tariff WHERE effective_from <= %s AND effective_to >= %s",
                                         (start, end)):
        if rate_class in out:
            raise SystemExit(f"two sets of {rate_class} rates cover {start} to {end}")
        out[rate_class] = params
    return out


def _usage(pg, ch, profile, start, end):
    market = {(d, h): p for d, h, p in pg.execute("SELECT * FROM market_price WHERE price_date BETWEEN %s AND %s", (start, end))}
    days = [start + timedelta(days=i) for i in range((end - start).days + 1)]
    rows = []
    for d in days:
        tou, ulo = periods_for(d)
        rows.append((d, [TOU.index(x) + 1 for x in tou], [ULO.index(x) + 1 for x in ulo],
                     [market.get((d, h), Decimal(0)) for h in range(24)]))
    ch.command("DROP TEMPORARY TABLE IF EXISTS price_hours")
    ch.command("CREATE TEMPORARY TABLE price_hours (read_date Date, tou Array(UInt8), ulo Array(UInt8), price Array(Decimal(18, 6)))")
    ch.insert("price_hours", rows, column_names=["read_date", "tou", "ulo", "price"])
    result = ch.query(USAGE, parameters={"profile": profile, "a": start, "b": end})
    return {r[0]: dict(zip(result.column_names, r)) for r in result.result_rows}, len(market) == 24 * len(days)


def run(pg, ch, start, end, profile="strict"):
    with exclusive(pg):
        rates, months = _rates(pg, start, end), billing_months(start, end)
        if "prices" not in rates:
            raise SystemExit(f"no single set of electricity prices covers {start} to {end}")
        if is_summer(start) != is_summer(end):
            raise SystemExit("the period crosses a season change, which isn't supported yet")
        usage, have_market = _usage(pg, ch, profile, start, end)
        run_id = pg.execute("INSERT INTO bill_run (period_start, period_end, profile) VALUES (%s, %s, %s) RETURNING bill_run_id",
                            (start, end, profile)).fetchone()[0]
        previous = {a: (bid, s, e, detail, total) for a, bid, s, e, detail, total in pg.execute(
            "SELECT account_id, bill_id, period_start, period_end, detail, total FROM bill b "
            "WHERE period_start <= %s AND period_end >= %s AND NOT EXISTS (SELECT 1 FROM bill n WHERE n.replaces = b.bill_id)",
            (end, start))}
        bills, holds, meters = [], [], []
        accounts = pg.execute("SELECT account_id, meter_id, rate_class, plan, active_from, active_to FROM account "
                              "WHERE active_from <= %s AND (active_to IS NULL OR active_to >= %s) ORDER BY account_id",
                              (end, start)).fetchall()
        for account, meter, rate_class, plan, opened, closed in accounts:
            u, old = usage.get(meter), previous.get(account)
            if old and (old[1], old[2]) != (start, end):
                reason = "Already billed for part of this period"
            elif opened > start or (closed and closed < end):
                reason = "Account opened or closed during the period"
            elif rate_class not in rates:
                reason = "No single set of rates covers this period"
            elif not u or u["days"] < (end - start).days + 1:
                reason = "Some days have no reads"
            elif u["unfinished"]:
                reason = "Reads still need review"
            elif u["sends_power"]:
                reason = "Sends power to the grid: net metering isn't supported yet"
            elif plan == "market" and not have_market:
                reason = "Market prices are missing for some hours"
            else:
                reason = None
            if reason:
                holds.append((run_id, account, reason))
                continue
            amounts = {"kwh": u["kwh"], "kw": Decimal(u["kw"]), "market_cost": u["market_cost"],
                       **{f"tou_{k}": v for k, v in zip(TOU, u["tou"])}, **{f"ulo_{k}": v for k, v in zip(ULO, u["ulo"])}}
            detail = calculate(rates[rate_class], rates["prices"], plan, amounts, months, is_summer(start))
            detail |= {"plan": plan, "rate_class": rate_class, "meter_id": meter, "kwh": str(u["kwh"]), "kw": str(amounts["kw"]),
                       "rates": [[r["code"], r["effective_from"]] for r in (rates[rate_class], rates["prices"])]}
            if old and old[3] == detail:
                continue
            total = Decimal(detail["total"])
            bills.append((run_id, account, start, end, old and old[0], json.dumps(detail), total, total - (old[4] if old else 0)))
            meters.append(meter)

        ch.command("DROP TEMPORARY TABLE IF EXISTS billed_meter")
        ch.command("CREATE TEMPORARY TABLE billed_meter (meter_id String)")
        if meters:
            ch.insert("billed_meter", [[m] for m in meters], column_names=["meter_id"])
        ch.command("""
            INSERT INTO bill_read
            SELECT {run:UInt64}, meter_id, channel, read_date, max(run_id) FROM vee_block
            WHERE profile = {profile:String} AND read_date BETWEEN {a:Date} AND {b:Date} AND channel IN ('KWH_DEL', 'KWH_REC')
              AND meter_id IN (SELECT meter_id FROM billed_meter)
            GROUP BY meter_id, channel, read_date""", parameters={"run": run_id, "profile": profile, "a": start, "b": end})
        with pg.transaction(), pg.cursor() as cur:
            with cur.copy("COPY bill (bill_run_id, account_id, period_start, period_end, replaces, detail, total, amount_due) "
                          "FROM STDIN") as copy:
                for b in bills:
                    copy.write_row(b)
            with cur.copy("COPY bill_hold FROM STDIN") as copy:
                for h in holds:
                    copy.write_row(h)
    reasons = {}
    for _, _, reason in holds:
        reasons[reason] = reasons.get(reason, 0) + 1
    return {"run": run_id, "accounts": len(accounts), "billed": sum(b[4] is None for b in bills),
            "corrected": sum(b[4] is not None for b in bills), "unchanged": len(accounts) - len(bills) - len(holds),
            "amount_due": str(sum((b[7] for b in bills), Decimal(0))), "held": reasons}

