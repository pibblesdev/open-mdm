"""Accounts: who is responsible for a meter and when, and what they are billed on.

What an account opened with is in `account`. Later changes to its plan, rate class or net metering are dated rows in
`account_change`, and apply to billing periods starting on or after `starts_on`, so older bills keep their terms.
"""
import csv
from datetime import date

import psycopg

from .review import Refused
from .vee import DAY, civic_holiday, easter, holidays

PLANS = {"tou": "time-of-use", "tiered": "tiered", "ulo": "ultra-low overnight", "market": "market price"}
CLASSES = {"residential": "residential", "gs_lt_50": "small business", "gs_50_4999": "business, 50 kW or more"}
FIELDS = ("rate_class", "plan", "net_metering")


def term(field, start="%s"):
    """SQL for one of account a's terms in a billing period starting on a given day. The latest notice wins."""
    return (f"coalesce((SELECT c.value FROM account_change c WHERE c.account_id = a.account_id AND c.field = '{field}' AND NOT c.cancelled "
            f"AND c.starts_on <= {start} ORDER BY c.received_on DESC, c.change_id DESC LIMIT 1), a.{field}::text)")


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


# ---- Looking up -------------------------------------------------------------

def search(pg, q):
    """The first 100 accounts whose number, or whose meter's, starts with q."""
    rows = pg.execute("SELECT account_id, meter_id, active_from, active_to FROM account WHERE starts_with(account_id, %s) OR starts_with(meter_id, %s) "
                      "ORDER BY account_id LIMIT 100", (q, q)).fetchall()
    return [dict(zip(("account_id", "meter_id", "active_from", "active_to"), r)) for r in rows]


def detail(pg, account, today=None):
    today = today or date.today()
    row = pg.execute(f"SELECT account_id, meter_id, active_from, active_to, {', '.join(map(term, FIELDS))} FROM account a WHERE account_id = %s",
                     (today, today, today, account)).fetchone()
    if not row:
        raise Refused(404, "No such account")
    out = dict(zip(("account_id", "meter_id", "active_from", "active_to", *FIELDS), row))
    table = lambda names, sql, *values: [dict(zip(names, r)) for r in pg.execute(sql, values)]
    return out | {
        "changes": table(("change_id", "field", "value", "received_on", "starts_on"),
                         "SELECT change_id, field, value, received_on, starts_on FROM account_change WHERE account_id = %s AND NOT cancelled "
                         "ORDER BY starts_on DESC, change_id DESC", account),
        "on_meter": table(("account_id", "active_from", "active_to"),
                          "SELECT account_id, active_from, active_to FROM account WHERE meter_id = %s ORDER BY active_from DESC", out["meter_id"]),
        "bills": table(("bill_id", "period_start", "period_end", "total", "cancelled"),
                       "SELECT bill_id, period_start, period_end, total::text, detail ? 'cancelled' FROM bill b WHERE account_id = %s "
                       "AND NOT EXISTS (SELECT 1 FROM bill n WHERE n.replaces = b.bill_id) ORDER BY period_start DESC LIMIT 36", account),
        "log": table(("at", "author", "entry"), "SELECT at, author, entry FROM account_log WHERE account_id = %s ORDER BY log_id DESC LIMIT 100", account)}


# ---- Changing ---------------------------------------------------------------

def _log(pg, account, author, entry):
    pg.execute("INSERT INTO account_log (account_id, author, entry) VALUES (%s, %s, %s)", (account, author, entry))


class _saving:
    """One transaction, with a clear refusal if a meter would have two accounts on the same day."""
    def __init__(self, pg):
        self.transaction = pg.transaction()

    def __enter__(self):
        self.transaction.__enter__()

    def __exit__(self, *error):
        try:
            return self.transaction.__exit__(*error)
        except psycopg.errors.ExclusionViolation:
            raise Refused(409, "Another account has this meter on some of those days. Nothing was saved.") from None


def _lock(pg, account):
    row = pg.execute("SELECT meter_id, active_from, active_to FROM account WHERE account_id = %s FOR UPDATE", (account,)).fetchone()
    if not row:
        raise Refused(404, f"No such account: {account}")
    return row


def _known_terms(pg, rate_class, plan):
    if not pg.execute("SELECT 1 FROM tariff WHERE rate_class = %s AND rate_class <> 'prices'", (rate_class,)).fetchone():
        raise Refused(422, f"Unknown rate class: {rate_class}")
    if plan not in PLANS:
        raise Refused(422, f"Unknown plan: {plan}")


def _close(pg, author, account, last_day):
    _, opened, closed = _lock(pg, account)
    if last_day and last_day < opened:
        raise Refused(422, f"The account opened on {opened}, so it can't close before then")
    if last_day != closed:
        pg.execute("UPDATE account SET active_to = %s WHERE account_id = %s", (last_day, account))
        _log(pg, account, author, f"Closed on {last_day}" if last_day else f"Reopened. It had closed on {closed}")


def close(pg, author, account, last_day):
    """Close an account at the end of a day, or reopen it if last_day is None."""
    with _saving(pg):
        _close(pg, author, account, last_day)


def _open(pg, author, account, meter, rate_class, plan, net_metering, first_day):
    account = account.strip().upper()
    if not account:
        raise Refused(422, "Give the new account a number")
    _known_terms(pg, rate_class, plan)
    if not pg.execute("SELECT 1 FROM meter WHERE meter_id = %s", (meter,)).fetchone():
        raise Refused(404, f"No such meter: {meter}")
    added = pg.execute("INSERT INTO account (account_id, meter_id, rate_class, plan, active_from, net_metering) VALUES (%s, %s, %s, %s, %s, %s) "
                       "ON CONFLICT (account_id) DO NOTHING", (account, meter, rate_class, plan, first_day, net_metering)).rowcount
    if not added:
        raise Refused(409, f"Account {account} already exists")
    _log(pg, account, author, f"Opened on {first_day}")
    return account


def open_account(pg, author, **new):
    with _saving(pg):
        return _open(pg, author, **new)


def move(pg, author, account, last_day, new=None):
    """Close an account and, if someone is moving in, open theirs on the same meter. Both happen, or neither."""
    with _saving(pg):
        meter = _lock(pg, account)[0]
        _close(pg, author, account, last_day)
        return new and _open(pg, author, meter=meter, **new)


def _change(pg, author, account, received, starts, values):
    """Record new terms. A second notice received the same day replaces the first."""
    _lock(pg, account)
    for field, value in values.items():
        same = pg.execute("SELECT change_id, value, starts_on FROM account_change WHERE account_id = %s AND field = %s AND received_on = %s AND NOT cancelled",
                          (account, field, received)).fetchone()
        if same and same[1:] == (value, starts):
            continue
        if same:
            pg.execute("UPDATE account_change SET cancelled = true WHERE change_id = %s", (same[0],))
        pg.execute("INSERT INTO account_change (account_id, field, value, received_on, starts_on) VALUES (%s, %s, %s, %s, %s)",
                   (account, field, value, received, starts))
        what = {"plan": f"Price plan: {PLANS.get(value, value)}", "rate_class": f"Rate class: {CLASSES.get(value, value)}",
                "net_metering": "Net metering started" if value == "true" else "Net metering ended"}[field]
        _log(pg, account, author, f"{what}, for billing periods starting on or after {starts}. Notice dated {received}")


def _plan_at(pg, account, day):
    return pg.execute(f"SELECT {term('plan')} FROM account a WHERE account_id = %s", (day, account)).fetchone()


def change(pg, author, account, received, starts=None, plan=None, rate_class=None, net_metering=None):
    """Change an account's terms from a billing period on. Only a price plan choice has a default start."""
    with _saving(pg):
        _lock(pg, account)
        if rate_class is None and net_metering is None and plan is None:
            raise Refused(422, "Choose what to change")
        if starts is None:
            if rate_class is not None or net_metering is not None:
                raise Refused(422, "Give the start date")
            starts = plan_start(received)
        if starts < received:
            raise Refused(422, "The change can't start before the notice")
        if rate_class is not None:
            if plan is None:
                raise Refused(422, "Give the price plan for the new rate class")
            _known_terms(pg, rate_class, plan)
        elif plan is not None:
            if plan not in PLANS or plan == "market":
                raise Refused(422, f"Customers can't choose this plan: {plan}")
            if _plan_at(pg, account, starts)[0] == "market":
                raise Refused(422, "This account pays market prices. Its plan can only change along with its rate class.")
        values = {"rate_class": rate_class, "plan": plan, "net_metering": None if net_metering is None else str(net_metering).lower()}
        _change(pg, author, account, received, starts, {k: v for k, v in values.items() if v is not None})
    return starts


def cancel_change(pg, author, account, change_id):
    with _saving(pg):
        _lock(pg, account)
        row = pg.execute("SELECT field, value, received_on FROM account_change WHERE change_id = %s AND account_id = %s AND NOT cancelled",
                         (change_id, account)).fetchone()
        if not row:
            raise Refused(404, "This change was already cancelled")
        # A new rate class brings its own plan, so the two stand or fall together.
        fields = ["rate_class", "plan"] if row[0] == "rate_class" else [row[0]]
        if row[0] == "plan" and pg.execute("SELECT 1 FROM account_change WHERE account_id = %s AND field = 'rate_class' AND received_on = %s AND NOT cancelled",
                                           (account, row[2])).fetchone():
            raise Refused(422, "This plan came with a rate class change. Cancel that instead.")
        pg.execute("UPDATE account_change SET cancelled = true WHERE account_id = %s AND received_on = %s AND field = ANY(%s) AND NOT cancelled",
                   (account, row[2], fields))
        _log(pg, account, author, f"Cancelled the change of {row[0].replace('_', ' ')} from the notice dated {row[2]}")


# ---- Files ------------------------------------------------------------------

def load_accounts(pg, path):
    """Add accounts, or update their dates, from a CSV. The terms in it are the ones an account opened with."""
    with open(path, newline="") as f:
        rows = [(r["account"], r["meter"], r["rate_class"], r["plan"], date.fromisoformat(r["active_from"]),
                 date.fromisoformat(r["active_to"]) if r["active_to"] else None, r.get("net_metering", "") == "yes") for r in csv.DictReader(f)]
    old = {r[0]: r for r in pg.execute("SELECT account_id, meter_id, rate_class, plan, active_from, active_to, net_metering, "
                                       "EXISTS (SELECT 1 FROM bill b WHERE b.account_id = a.account_id) FROM account a")}
    changed = [r[0] for r in rows if r[0] in old and old[r[0]][7] and (old[r[0]][2:4], old[r[0]][6]) != (r[2:4], r[6])]
    if changed:
        raise Refused(422, f"Nothing was saved. {len(changed)} accounts with bills have a different plan, rate class or net metering in this file, starting with "
                           f"{changed[0]}. That would rewrite bills already sent: use the Accounts page or the changes command.")
    with _saving(pg), pg.cursor() as cur:
        cur.executemany("INSERT INTO account VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (account_id) DO UPDATE SET "
                        "meter_id = excluded.meter_id, rate_class = excluded.rate_class, plan = excluded.plan, "
                        "active_from = excluded.active_from, active_to = excluded.active_to, net_metering = excluded.net_metering", rows)
        for r in rows:
            if r[0] in old and old[r[0]][4:6] != r[4:6]:
                _log(pg, r[0], "file", f"Open from {r[4]}" + (f" to {r[5]}" if r[5] else ""))
    return len(rows)


def load_changes(pg, path):
    """Record changes of plan, rate class or net metering (yes or no) from a CSV. All are saved, or none."""
    out = []
    with open(path, newline="") as f, pg.transaction():
        for r in csv.DictReader(f):
            day = lambda k: date.fromisoformat(r[k]) if r.get(k) else None
            try:
                starts = change(pg, "file", r["account"], day("received"), day("starts"), r.get("plan") or None, r.get("rate_class") or None,
                                {"yes": True, "no": False}.get(r.get("net_metering", "")))
            except Refused as e:
                raise Refused(e.code, f"Nothing was saved. {r['account']}: {e.message}") from None
            out.append((r["account"], starts))
    return out
