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
from .vee import DAY, easter, holidays

TARIFFS = Path(__file__).parent / "tariffs"
LOCAL, READ_DAY = ZoneInfo("America/Toronto"), timezone(timedelta(hours=-5))
TOU, ULO = ("off", "mid", "on"), ("night", "off", "mid", "on")
NAMES = {"off": "Off-peak", "mid": "Mid-peak", "on": "On-peak", "night": "Ultra-low overnight"}
CENT = Decimal("0.01")


def cents(x):
    return x.quantize(CENT, ROUND_HALF_UP)


# ---- Prices by hour ---------------------------------------------------------

def civic_holiday(year):
    first = date(year, 8, 1)
    return first + timedelta(days=-first.weekday() % 7)


def price_holidays(year):
    """Days with holiday prices. One that falls on a weekend moves to the next free weekday."""
    out = set()
    for d in sorted(holidays(year) | {civic_holiday(year)}):
        while d.weekday() >= 5 or d in out:
            d += DAY
        out.add(d)
    return out


def is_business_day(d):
    """As the Standard Supply Service Code defines it, using the Legislation Act's holidays (section 88). They differ from price holidays."""
    y, christmas = d.year, date(d.year, 12, 25).weekday()
    off = holidays(y) | {civic_holiday(y), easter(y) + DAY, date(y, 11, 11)}
    off |= {date(y, m, 2) for m in (1, 7) if date(y, m, 1).weekday() == 6} | ({date(y, 12, 27)} if christmas >= 5 else set())
    return d.weekday() < 5 and d not in off


def plan_start(received):
    """The first day after ten business days, counting the day the notice arrived (Standard Supply Service Code, 3.5.4 and 3.5.7)."""
    d, count = received, 0
    while True:
        count += is_business_day(d)
        d += DAY
        if count == 10:
            return d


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


def _tiers(kwh, limit):
    """Split each part's kWh between the two tiers. The limit covers the whole bill, shared in proportion to use."""
    total, used, before, out = sum(kwh, Decimal(0)), Decimal(0), Decimal(0), []
    for q in kwh:
        used += q
        first = (min(total, limit) * used / total).quantize(Decimal("0.001"), ROUND_HALF_UP) if total else Decimal(0)
        out.append((first - before, q - first + before))
        before = first
    return out


def _electricity(parts, plan, key, months):
    """(label, quantity, rate) for each part's electricity, on any plan but market."""
    if plan == "tiered":
        days = sum(p["days"] for p in parts)
        limit = sum(p["prices"]["tiered"]["threshold_kwh"]["residential" if p["tariff"]["rate_class"] == "residential" else "other"]
                    ["summer" if p["summer"] else "winter"] * p["days"] for p in parts) * months / days
        return [[("Tier 1", first, Decimal(p["prices"]["tiered"]["first"])), ("Tier 2", rest, Decimal(p["prices"]["tiered"]["rest"]))]
                for p, (first, rest) in zip(parts, _tiers([p[key]["kwh"] for p in parts], limit))]
    if plan == "market":
        return [[] for _ in parts]
    return [[(NAMES[k], p[key][f"{plan}_{k}"], Decimal(p["prices"][plan][k])) for k in (TOU if plan == "tou" else ULO)] for p in parts]


class _Lines:
    """Bill lines. The same charge at the same rate in several parts of the period becomes one line."""
    def __init__(self):
        self.items, self.order = {}, {}

    def add(self, part, group, label, unit, rate, quantity):
        self.order.setdefault((group, label), len(self.order))
        item = self.items.setdefault((group, label, unit, rate), {"quantity": Decimal(0), "from": part["start"]})
        item["quantity"] += quantity
        item["to"] = part["end"]

    def done(self, start, end, scale):
        """Rounded lines. scale turns days into months, and days at a demand into kW months."""
        out = []
        for (group, label, unit, rate), item in sorted(self.items.items(), key=lambda x: (self.order[x[0][:2]], x[1]["from"])):
            quantity = item["quantity"]
            if unit in scale:
                share, size = scale[unit]
                quantity = (quantity * share).quantize(Decimal("0.000001"), ROUND_HALF_UP) * size
            amount = cents(quantity * rate)
            if amount:
                line = {"group": group, "label": label, "quantity": f"{quantity.normalize() + 0:f}", "unit": unit, "rate": str(rate), "amount": str(amount)}
                if (item["from"], item["to"]) != (start, end):
                    line |= {"from": str(item["from"]), "to": str(item["to"])}
                out.append(line)
        return out


def _total(lines):
    return sum((Decimal(x["amount"]) for x in lines), Decimal(0))


def _taxes(parts, subtotal, weights):
    """HST and rebate. When their rates change partway, the subtotal is shared out by each part's charges."""
    rates = [(Decimal(p["prices"]["hst"]), Decimal(p["prices"]["rebate"]) if p["tariff"]["rebate"] else Decimal(0)) for p in parts]
    whole, left, hst, rebate = sum(weights, Decimal(0)), subtotal, Decimal(0), Decimal(0)
    groups = list(dict.fromkeys(rates))
    for g in groups:
        share = left if g == groups[-1] or not whole else cents(subtotal * sum(w for w, r in zip(weights, rates) if r == g) / whole)
        left -= share
        hst += cents(share * g[0])
        rebate -= cents(share * g[1])
    return hst, rebate


def calculate(parts, plan, months=Decimal(1), kw=Decimal(0), credit=None):
    """Work out one bill.

    parts: the billing period, split wherever rates change. Each has start, end, days, summer, tariff, prices and
    used: Decimals for kwh, market_cost, and kWh per price period as tou_* and ulo_*. With net metering also sent.
    kw: highest demand in the whole period. credit: opening net metering balance, or None without net metering.
    """
    start, end, days = parts[0]["start"], parts[-1]["end"], sum(p["days"] for p in parts)
    lines, weights, by_loss = _Lines(), [], {}
    for p, electricity in zip(parts, _electricity(parts, plan, "used", months)):
        t, used = p["tariff"], p["used"]
        kwh, loss = used["kwh"], Decimal(t["loss_factor"])
        cost = Decimal(0)
        for label, quantity, rate in electricity:
            lines.add(p, "electricity", label, "kWh", rate, quantity)
            cost += quantity * rate
        if plan == "market":
            cost = used["market_cost"]
        group = by_loss.setdefault(loss, {"start": p["start"], "kwh": Decimal(0), "cost": Decimal(0)})
        group["kwh"], group["cost"], group["end"] = group["kwh"] + kwh, group["cost"] + cost, p["end"]
        weight = cost * loss
        for c in t["charges"]:
            if c.get("only", plan) != plan:
                continue
            rate = Decimal(c["rate"])
            unit, quantity, months_kw = {"month": ("month", p["days"], 1), "kw": ("kW", p["days"], kw), "kwh": ("kWh", kwh, None),
                                         "kwh_loss": ("kWh", kwh * loss, None)}[c["basis"]]
            lines.add(p, c["group"], c["label"], unit, rate, Decimal(quantity))
            weight += rate * quantity * (months_kw * months / days if months_kw is not None else 1)
        weights.append(weight)
    lines = lines.done(start, end, {"month": (months / days, Decimal(1)), "kW": (months / days, kw)})

    bought = _total(x for x in lines if x["group"] == "electricity")
    for n, (loss, g) in enumerate(by_loss.items()):
        dates = {"from": str(g["start"]), "to": str(g["end"])} if len(by_loss) > 1 else {}
        if plan == "market":   # the hourly price already varies, so show the average the customer paid
            average = (g["cost"] / g["kwh"]).quantize(Decimal("0.000001")) if g["kwh"] else Decimal(0)
            lines.insert(n, {"group": "electricity", "label": "Market price, including losses", "quantity": f"{(g['kwh'] * loss).normalize() + 0:f}",
                             "unit": "kWh", "rate": str(average), "amount": str(cents(g["cost"] * loss)), **dates})
        else:
            quantity = bought if len(by_loss) == 1 else cents(g["cost"])
            if amount := cents(quantity * (loss - 1)):
                lines.append({"group": "delivery", "label": "Line losses", "quantity": str(quantity), "unit": "$",
                              "rate": str(loss - 1), "amount": str(amount), **dates})

    detail = {}
    if credit is not None:
        # O. Reg. 541/05, section 8: credits cover charges based on use or demand, never the fixed ones.
        # Power sent earns the same per-kWh rates as power used, without line losses.
        earned = _credit_lines(parts, plan, months, start, end)
        available = _total(earned) + credit
        applied = min(available, _total(x for x in lines if x["unit"] != "month"))
        detail["net_metering"] = {"sent_kwh": str(sum((p["sent"]["kwh"] for p in parts), Decimal(0))), "lines": earned, "earned": str(_total(earned)),
                                  "opening": str(credit), "applied": str(applied), "balance": str(available - applied)}
        if applied:
            lines.append({"group": "credit", "label": "Net metering credit", "quantity": "1", "unit": "", "rate": "", "amount": str(-applied)})

    subtotal = _total(lines)
    hst, rebate = _taxes(parts, subtotal, weights)
    return {"lines": lines, "subtotal": str(subtotal), "hst": str(hst), "rebate": str(rebate), "total": str(subtotal + hst + rebate)} | detail


def _credit_lines(parts, plan, months, start, end):
    lines, cost = _Lines(), Decimal(0)
    for p, electricity in zip(parts, _electricity(parts, plan, "sent", months)):
        for label, quantity, rate in electricity:
            lines.add(p, "credit", label, "kWh", rate, quantity)
        cost += p["sent"]["market_cost"]
        per_kwh = sum((Decimal(c["rate"]) for c in p["tariff"]["charges"] if c["basis"] in ("kwh", "kwh_loss") and c.get("only", plan) == plan), Decimal(0))
        lines.add(p, "credit", "Delivery and regulatory charges per kWh", "kWh", per_kwh, p["sent"]["kwh"])
    out = lines.done(start, end, {})
    if plan == "market" and cents(cost):
        kwh = sum((p["sent"]["kwh"] for p in parts), Decimal(0))
        out.insert(0, {"group": "credit", "label": "Market price", "quantity": str(kwh), "unit": "kWh",
                       "rate": str((cost / kwh).quantize(Decimal("0.000001"))), "amount": str(cents(cost))})
    return out


def close_credit(detail, start, end, since, actual_reading, final):
    """Carry the balance forward, or end it: after 12 months of carrying one, or with the account's last bill."""
    n = detail["net_metering"]
    balance, since = Decimal(n["balance"]), since or start
    year_on = date(since.year + 1, since.month, min(since.day, 28) if since.month == 2 else since.day)
    if balance > 0 and (final or (end + DAY >= year_on and actual_reading)):
        n |= {"expired": str(balance), "balance": "0"}
        balance = Decimal(0)
    n["since"] = str(since) if balance > 0 else None


# ---- A billing run ----------------------------------------------------------

USAGE = """
WITH
  per_version AS (
    SELECT read_date, meter_id, channel, run_id, vals, interval_min, end_reg,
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
                   arraySum(arrayMap((v, h) -> toDecimal128(ifNull(v, 0), 3) * p.price[h], vals, hours)),
                   end_reg IS NOT NULL), run_id) AS x, any(p.part) AS part
    FROM per_version AS v INNER JOIN price_hours AS p ON p.read_date = v.read_date
    GROUP BY read_date, meter_id, channel
  )
SELECT account_id, part, countIf(channel = 'KWH_DEL') AS days, countIf(NOT x.1) AS unfinished,
       maxIf(x.3, channel = 'KWH_DEL') AS kw, countIf(channel = 'KWH_DEL' AND read_date = last_day AND x.7) > 0 AS actual_reading,
       (sumIf(x.2, channel = 'KWH_DEL'), sumForEachIf(x.4, channel = 'KWH_DEL'), sumForEachIf(x.5, channel = 'KWH_DEL'), sumIf(x.6, channel = 'KWH_DEL')) AS used,
       (sumIf(x.2, channel = 'KWH_REC'), sumForEachIf(x.4, channel = 'KWH_REC'), sumForEachIf(x.5, channel = 'KWH_REC'), sumIf(x.6, channel = 'KWH_REC')) AS sent
FROM per_day INNER JOIN account_days USING (meter_id)
WHERE read_date BETWEEN first_day AND last_day
GROUP BY account_id, part ORDER BY account_id, part
"""


def load_tariffs(pg):
    for path in sorted(TARIFFS.glob("*.json")):
        t = json.loads(path.read_text())
        key = (t["code"], t["effective_from"])
        pg.execute("INSERT INTO tariff VALUES (%s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                   (t["code"], t["rate_class"], t["effective_from"], t["effective_to"], json.dumps(t)))
        if pg.execute("SELECT params FROM tariff WHERE code = %s AND effective_from = %s", key).fetchone()[0] != t:
            raise SystemExit(f"{path.name} changed after it was loaded. Rates in use can't be edited; add a new version.")


def _parts(pg, start, end):
    """Split a period wherever a rate or season starts, with the rates in force in each part, by class."""
    rows = pg.execute("SELECT rate_class, effective_from, effective_to, params FROM tariff WHERE effective_from <= %s AND effective_to >= %s",
                      (end, start)).fetchall()
    starts = {start} | {r[1] for r in rows if r[1] > start} | {r[2] + DAY for r in rows if r[2] < end}
    starts |= {d for y in range(start.year, end.year + 1) for d in (date(y, 5, 1), date(y, 11, 1)) if start < d <= end}
    starts = sorted(starts)
    out = []
    for a, b in zip(starts, [d - DAY for d in starts[1:]] + [end]):
        rates = {}
        for rate_class, first, last, params in rows:
            if first <= a and last >= b:
                if rate_class in rates:
                    raise SystemExit(f"two sets of {rate_class} rates cover {a} to {b}")
                rates[rate_class] = params
        if "prices" not in rates:
            raise SystemExit(f"no electricity prices cover {a} to {b}")
        out.append({"start": a, "end": b, "days": (b - a).days + 1, "summer": is_summer(a), "rates": rates})
    return out


def _amounts(kwh, tou, ulo, market_cost):
    """An empty array means the meter doesn't measure this direction."""
    return {"kwh": Decimal(kwh), "market_cost": Decimal(market_cost), **{f"tou_{k}": v for k, v in zip(TOU, tou or [Decimal(0)] * 3)},
            **{f"ulo_{k}": v for k, v in zip(ULO, ulo or [Decimal(0)] * 4)}}


def _usage(pg, ch, profile, parts, accounts):
    """Usage by account and part of the period, counting only the days each account was open."""
    start, end = parts[0]["start"], parts[-1]["end"]
    market = {(d, h): p for d, h, p in pg.execute("SELECT * FROM market_price WHERE price_date BETWEEN %s AND %s", (start, end))}
    rows = []
    for n, p in enumerate(parts):
        for d in (p["start"] + timedelta(days=i) for i in range(p["days"])):
            tou, ulo = periods_for(d)
            rows.append((d, n, [TOU.index(x) + 1 for x in tou], [ULO.index(x) + 1 for x in ulo],
                         [market.get((d, h), Decimal(0)) for h in range(24)]))
    ch.command("DROP TEMPORARY TABLE IF EXISTS price_hours")
    ch.command("CREATE TEMPORARY TABLE price_hours (read_date Date, part UInt8, tou Array(UInt8), ulo Array(UInt8), price Array(Decimal(18, 6)))")
    ch.insert("price_hours", rows, column_names=["read_date", "part", "tou", "ulo", "price"])
    ch.command("DROP TEMPORARY TABLE IF EXISTS account_days")
    ch.command("CREATE TEMPORARY TABLE account_days (account_id String, meter_id String, first_day Date, last_day Date)")
    if accounts:
        ch.insert("account_days", [(a.id, a.meter, a.first, a.last) for a in accounts], column_names=["account_id", "meter_id", "first_day", "last_day"])
    out = {}
    for account, part, days, unfinished, kw, actual, used, sent in ch.query(USAGE, parameters={"profile": profile, "a": start, "b": end}).result_rows:
        u = out.setdefault(account, {"days": 0, "unfinished": 0, "kw": Decimal(0), "actual": False, "parts": {}})
        u["days"] += days
        u["unfinished"] += unfinished
        u["kw"] = max(u["kw"], Decimal(kw))
        u["actual"] |= bool(actual)
        u["parts"][part] = {"used": _amounts(*used), "sent": _amounts(*sent)}
    return out, len(market) == 24 * len(rows)


class _Account:
    """An account, and the days of the billing period it was open."""
    def __init__(self, row, start, end):
        self.id, self.meter, self.rate_class, self.plan, opened, closed, self.net_metering = row
        self.first, self.last = max(start, opened), min(end, closed or end)
        self.final = closed == self.last


CANCELLED = {"cancelled": True, "lines": [], "subtotal": "0", "hst": "0", "rebate": "0", "total": "0", "kwh": "0", "kw": "0", "rates": []}
# The plan in force for a billing period starting on a given day. A period never mixes plans.
PLAN = ("coalesce((SELECT c.plan FROM plan_change c WHERE c.account_id = a.account_id AND c.starts_on <= %s "
        "ORDER BY c.received_on DESC LIMIT 1), a.plan)")
CURRENT = "NOT EXISTS (SELECT 1 FROM bill n WHERE n.replaces = b.bill_id)"


def run(pg, ch, start, end, profile="strict"):
    """Bill every account for the days it was open between start and end. Running a period again corrects its bills."""
    with exclusive(pg):
        parts, length = _parts(pg, start, end), (end - start).days + 1
        accounts = [_Account(row, start, end) for row in pg.execute(
            f"SELECT account_id, meter_id, rate_class, {PLAN}, active_from, active_to, net_metering FROM account a "
            "WHERE active_from <= %s AND (active_to IS NULL OR active_to >= %s) ORDER BY account_id", (start, end, start))]
        usage, have_market = _usage(pg, ch, profile, parts, accounts)
        run_id = pg.execute("INSERT INTO bill_run (period_start, period_end, profile) VALUES (%s, %s, %s) RETURNING bill_run_id",
                            (start, end, profile)).fetchone()[0]
        previous, others = {}, {}
        for account, bill_id, first, last, detail, total, same_period in pg.execute(f"""
                SELECT account_id, bill_id, b.period_start, b.period_end, detail, total, (r.period_start, r.period_end) = (%s, %s)
                FROM bill b JOIN bill_run r USING (bill_run_id)
                WHERE b.period_start <= %s AND b.period_end >= %s AND {CURRENT}""", (start, end, end, start)):
            if same_period:
                previous[account] = (bill_id, first, last, detail, total)
            elif "cancelled" not in detail:
                others.setdefault(account, []).append((first, last))
        # The bill before this one, which holds the opening net metering balance.
        before = {a: (e, net) for a, e, net in pg.execute(f"""
            SELECT DISTINCT ON (account_id) account_id, period_end, detail->'net_metering' FROM bill b
            WHERE period_end < %s AND NOT detail ? 'cancelled' AND {CURRENT}
            ORDER BY account_id, period_end DESC""", (start,))}
        bills, holds = [], []

        def save(account, first, last, detail):
            old, total = previous.get(account), Decimal(detail["total"])
            if not old or old[1:4] != (first, last, detail):
                bills.append((run_id, account, first, last, old and old[0], json.dumps(detail), total, total - (old[4] if old else 0)))

        for a in accounts:
            u, days = usage.get(a.id), (a.last - a.first).days + 1
            if any(first <= a.last and last >= a.first for first, last in others.get(a.id, [])):
                reason = "Already billed for part of this period"
            elif any(a.rate_class not in p["rates"] for p in parts if p["start"] <= a.last and p["end"] >= a.first):
                reason = "No rates cover the whole period"
            elif not u or u["days"] < days:
                reason = "Some days have no reads"
            elif u["unfinished"]:
                reason = "Reads still need review"
            elif not a.net_metering and any(p["sent"]["kwh"] for p in u["parts"].values()):
                reason = "Sends power to the grid without a net metering agreement"
            elif a.net_metering and a.id in before and before[a.id][0] != a.first - DAY:
                reason = "The period before this one must be billed first"
            elif a.plan == "market" and not have_market:
                reason = "Market prices are missing for some hours"
            else:
                reason = None
            if reason:
                holds.append((run_id, a.id, reason))
                continue
            mine = []
            for n, p in enumerate(parts):
                first, last = max(p["start"], a.first), min(p["end"], a.last)
                if first <= last:
                    mine.append({**p, **u["parts"][n], "start": first, "end": last, "days": (last - first).days + 1,
                                 "tariff": p["rates"][a.rate_class], "prices": p["rates"]["prices"]})
            # Part of a period is charged by its share of the days, so a move costs both customers one period between them.
            months = billing_months(start, end) * days / length
            last_net = (before[a.id][1] or {}) if a.net_metering and a.id in before else {}
            detail = calculate(mine, a.plan, months, u["kw"], Decimal(last_net.get("balance", 0)) if a.net_metering else None)
            if a.net_metering:
                since = last_net.get("since")
                close_credit(detail, a.first, a.last, since and date.fromisoformat(since), u["actual"], a.final)
            versions = dict.fromkeys((t["code"], t["effective_from"]) for p in mine for t in (p["tariff"], p["prices"]))
            detail |= {"plan": a.plan, "rate_class": a.rate_class, "meter_id": a.meter, "kwh": str(sum(p["used"]["kwh"] for p in mine)),
                       "kw": str(u["kw"]), "rates": [list(v) for v in versions]}
            save(a.id, a.first, a.last, detail)

        # Billed earlier, but it turns out the account wasn't open at all in this period.
        for account in previous.keys() - {a.id for a in accounts}:
            _, first, last, detail, _ = previous[account]
            save(account, first, last, CANCELLED | {k: detail[k] for k in ("plan", "rate_class", "meter_id")})

        ch.command("DROP TEMPORARY TABLE IF EXISTS billed")
        ch.command("CREATE TEMPORARY TABLE billed (account_id String)")
        if bills:
            ch.insert("billed", [[b[1]] for b in bills], column_names=["account_id"])
        ch.command("""
            INSERT INTO bill_read
            SELECT {run:UInt64}, meter_id, channel, read_date, max(run_id)
            FROM vee_block INNER JOIN (SELECT * FROM account_days WHERE account_id IN (SELECT account_id FROM billed)) AS d USING (meter_id)
            WHERE profile = {profile:String} AND read_date BETWEEN {a:Date} AND {b:Date} AND channel IN ('KWH_DEL', 'KWH_REC')
              AND read_date BETWEEN first_day AND last_day
            GROUP BY meter_id, channel, read_date""", parameters={"run": run_id, "profile": profile, "a": start, "b": end})
        with pg.transaction(), pg.cursor() as cur:
            with cur.copy("COPY bill (bill_run_id, account_id, period_start, period_end, replaces, detail, total, amount_due) "
                          "FROM STDIN") as copy:
                for b in bills:
                    copy.write_row(b)
            with cur.copy("COPY bill_hold FROM STDIN") as copy:
                for h in holds:
                    copy.write_row(h)
        # A changed credit balance makes the account's next bill out of date.
        stale = pg.execute("""
            SELECT count(*), min(n.period_start) FROM bill b JOIN bill n ON n.account_id = b.account_id AND n.period_start = b.period_end + 1
            WHERE b.bill_run_id = %s AND NOT EXISTS (SELECT 1 FROM bill x WHERE x.replaces = n.bill_id)
              AND (n.detail->'net_metering'->>'opening')::numeric <> (b.detail->'net_metering'->>'balance')::numeric""", (run_id,)).fetchone()
    reasons = {}
    for _, _, reason in holds:
        reasons[reason] = reasons.get(reason, 0) + 1
    cancelled = len(previous.keys() - {a.id for a in accounts})
    return {"run": run_id, "accounts": len(accounts), "billed": sum(b[4] is None for b in bills),
            "corrected": sum(b[4] is not None for b in bills), "unchanged": len(accounts) + cancelled - len(bills) - len(holds),
            "amount_due": str(sum((b[7] for b in bills), Decimal(0))), "held": reasons,
            **({"next_bills_to_run_again": stale[0], "starting": str(stale[1])} if stale[0] else {})}



def periods_to_run_again(pg):
    """Periods already billed whose bills no longer fit their accounts, such as after late notice of a move or a plan change."""
    return pg.execute(f"""
        WITH period AS (SELECT DISTINCT period_start AS first, period_end AS last FROM bill_run),
             present AS (SELECT b.*, r.period_start AS first, r.period_end AS last, detail ? 'cancelled' AS cancelled
                         FROM bill b JOIN bill_run r USING (bill_run_id) WHERE {CURRENT}),
             held AS (SELECT DISTINCT account_id, period_start AS first, period_end AS last FROM bill_hold JOIN bill_run USING (bill_run_id))
        SELECT p.first, p.last, count(*) FROM period p CROSS JOIN account a
        LEFT JOIN present b ON (b.account_id, b.first, b.last) = (a.account_id, p.first, p.last)
        LEFT JOIN held h ON (h.account_id, h.first, h.last) = (a.account_id, p.first, p.last)
        WHERE CASE WHEN a.active_from > p.last OR a.active_to < p.first THEN NOT b.cancelled
                   WHEN b.bill_id IS NULL THEN h.account_id IS NULL
                   ELSE b.cancelled OR b.detail->>'plan' <> {PLAN.replace('%s', 'p.first')} OR (b.period_start, b.period_end) <> (greatest(a.active_from, p.first), least(a.active_to, p.last)) END
        GROUP BY 1, 2 ORDER BY 1, 2""").fetchall()


# ---- Power used with no account ---------------------------------------------

def without_account(pg, ch, start, end, profile="strict"):
    """Days in the period when a meter had no account, with the power used, largest first."""
    gaps = pg.execute("""
        SELECT m.meter_id, lower(gap), upper(gap) - 1,
               (SELECT account_id FROM account p WHERE p.meter_id = m.meter_id AND p.active_to < lower(gap) ORDER BY p.active_to DESC LIMIT 1)
        FROM meter m LEFT JOIN (SELECT meter_id, range_agg(daterange(active_from, active_to, '[]')) AS open FROM account GROUP BY 1) a USING (meter_id)
        CROSS JOIN LATERAL unnest(datemultirange(daterange(%s, %s, '[]')) - coalesce(a.open, '{}')) AS gap""", (start, end)).fetchall()
    if not gaps:
        return []
    ch.command("DROP TEMPORARY TABLE IF EXISTS gap")
    ch.command("CREATE TEMPORARY TABLE gap (meter_id String, first_day Date, last_day Date)")
    ch.insert("gap", [g[:3] for g in gaps], column_names=["meter_id", "first_day", "last_day"])
    used = {(m, first): (kwh, days) for m, first, kwh, days in ch.query("""
        SELECT meter_id, first_day, sumIf(x.2, x.1) AS kwh, countIf(x.1) AS days
        FROM (SELECT meter_id, read_date, argMax((NOT arrayExists(s -> s NOT IN ('VAL', 'EST'), status), arraySum(arrayMap(v -> ifNull(v, 0), vals))), run_id) AS x
              FROM vee_block WHERE profile = {profile:String} AND read_date BETWEEN {a:Date} AND {b:Date} AND channel = 'KWH_DEL'
                AND meter_id IN (SELECT meter_id FROM gap) GROUP BY meter_id, read_date) AS r
        INNER JOIN gap USING (meter_id) WHERE read_date BETWEEN first_day AND last_day GROUP BY meter_id, first_day""",
        parameters={"profile": profile, "a": start, "b": end}).result_rows}
    out = []
    for meter, first, last, account in gaps:
        kwh, days = used.get((meter, first), (Decimal(0), 0))
        unread = (last - first).days + 1 - days
        if kwh or unread:
            out.append({"meter_id": meter, "first": first, "last": last, "kwh": str(kwh), "days_without_reads": unread, "previous_account": account})
    return sorted(out, key=lambda g: (-Decimal(g["kwh"]), g["meter_id"], g["first"]))
