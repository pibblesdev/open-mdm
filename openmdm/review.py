"""The review queue, and recording what a person decided about a held read."""
from datetime import timedelta
from decimal import Decimal, InvalidOperation

from .db import exclusive
from .vee import day_kind

COLUMNS = ["profile", "read_date", "meter_id", "channel", "run_id", "profile_version", "load_id", "interval_min",
           "start_reg", "end_reg", "vals", "status", "method", "fail", "author", "reason"]


class Refused(Exception):
    def __init__(self, code, message):
        super().__init__(message)
        self.code, self.message = code, message


def _rows(result):
    return [dict(zip(result.column_names, r)) for r in result.result_rows]


def queue(ch, profile, start, end):
    """Blocks whose current version still has a read that needs a person."""
    return _rows(ch.query("""
        SELECT read_date, meter_id, channel, countEqual(status, 'NVE') AS held, length(status) AS intervals,
               arrayReduce('groupBitOr', arrayFilter((f, s) -> s = 'NVE', fail, status)) AS fail_bits
        FROM vee_block
        WHERE profile = {p:String} AND read_date BETWEEN {a:Date} AND {b:Date}
          AND (read_date, meter_id, channel, run_id) IN (
            SELECT read_date, meter_id, channel, max(run_id) FROM vee_block
            WHERE profile = {p:String} AND read_date BETWEEN {a:Date} AND {b:Date}
              AND (read_date, meter_id, channel) IN (
                SELECT read_date, meter_id, channel FROM vee_block
                WHERE profile = {p:String} AND read_date BETWEEN {a:Date} AND {b:Date} AND has(status, 'NVE'))
            GROUP BY read_date, meter_id, channel)
          AND has(status, 'NVE')
        ORDER BY read_date DESC, meter_id, channel LIMIT 1000""", parameters={"p": profile, "a": start, "b": end}))


def _versions(ch, profile, d, meter, channel):
    return _rows(ch.query(f"""
        SELECT {', '.join(COLUMNS)}, created_at FROM vee_block
        WHERE profile = {{p:String}} AND read_date = {{d:Date}} AND meter_id = {{m:String}} AND channel = {{c:String}}
        ORDER BY run_id DESC""", parameters={"p": profile, "d": d, "m": meter, "c": channel}))


def _register_use(pg, block):
    """Energy the register says was used, or None when a reading is missing."""
    if block["start_reg"] is None or block["end_reg"] is None:
        return None
    used = block["end_reg"] - block["start_reg"]
    if used < 0:
        used += pg.execute("SELECT register_max FROM meter_channel WHERE meter_id = %s AND channel = %s",
                           (block["meter_id"], block["channel"])).fetchone()[0]
    return used


def _tolerance(pg, block):
    return Decimal(str(pg.execute("SELECT params->'sum_check_kwh' FROM vee_profile WHERE name = %s AND version = %s",
                                  (block["profile"], block["profile_version"])).fetchone()[0]))


def _typical(ch, block):
    """Average of up to five recent same weekdays with fully validated reads."""
    d = block["read_date"]
    rows = ch.query("""
        SELECT read_date, vals, status FROM vee_block
        WHERE profile = {p:String} AND read_date BETWEEN {d:Date} - 30 AND {d:Date} - 1
          AND meter_id = {m:String} AND channel = {c:String}
        ORDER BY run_id DESC LIMIT 1 BY read_date""",
        parameters={"p": block["profile"], "d": d, "m": block["meter_id"], "c": block["channel"]}).result_rows
    good = sorted(((day, vals) for day, vals, status in rows if set(status) == {"VAL"}
                   and len(vals) == len(block["vals"]) and day_kind(day) == day_kind(d)), reverse=True)[:5]
    if not good:
        return None
    return [round(float(sum(v)) / len(good), 3) for v in zip(*(vals for _, vals in good))]


def detail(pg, ch, profile, d, meter, channel):
    versions = _versions(ch, profile, d, meter, channel)
    if not versions:
        raise Refused(404, "No such read")
    b = versions[0]
    used = _register_use(pg, b)
    number = lambda x: None if x is None else float(x)
    unit = pg.execute("SELECT unit FROM meter_channel WHERE meter_id = %s AND channel = %s", (meter, channel)).fetchone()[0]
    return {
        "read_date": d, "meter_id": meter, "channel": channel, "unit": unit, "run_id": b["run_id"],
        "interval_min": b["interval_min"], "start_reg": number(b["start_reg"]), "end_reg": number(b["end_reg"]),
        "register_use": number(used), "tolerance": float(_tolerance(pg, b)),
        "values": [number(v) for v in b["vals"]], "status": b["status"], "fail": b["fail"], "typical": _typical(ch, b),
        "history": [{"run_id": v["run_id"], "created_at": v["created_at"].isoformat() + "Z", "author": v["author"],
                     "reason": v["reason"], "held": v["status"].count("NVE"), "estimated": v["status"].count("EST")}
                    for v in versions],
    }


def _parse(values, count):
    if len(values) != count:
        raise Refused(422, f"Expected {count} intervals")
    out = []
    for v in values:
        try:
            x = Decimal(v).quantize(Decimal("0.001")) if v is not None else None
        except InvalidOperation:
            raise Refused(422, "Every interval needs a number") from None
        if x is None or not x.is_finite() or x != Decimal(v) or not 0 <= x < 10**9:
            raise Refused(422, "Every interval needs a value of zero or more, with at most three decimals")
        out.append(x)
    return out


def decide(pg, ch, author, profile, d, meter, channel, run_id, values, reason, allow_mismatch):
    """Save a person's values as a new version. Unchanged reads are verified, changed ones are edited."""
    reason = reason.strip()
    if not reason:
        raise Refused(422, "Give a reason")
    with exclusive(pg):
        versions = _versions(ch, profile, d, meter, channel)
        if not versions:
            raise Refused(404, "No such read")
        b = versions[0]
        if b["run_id"] != run_id or "NVE" not in b["status"]:
            raise Refused(409, "This read has changed since you opened it. Reload it and check again.")
        new = _parse(values, len(b["vals"]))
        used = _register_use(pg, b)
        if used is not None and abs(sum(new) - used) > _tolerance(pg, b) and not allow_mismatch:
            raise Refused(422, "These values don't add up to the register. Confirm that you want to save them anyway.")
        status, method = list(b["status"]), list(b["method"])
        for i, (old, x) in enumerate(zip(b["vals"], new)):
            if old != x:
                status[i], method[i] = "EST", "EDT"
            elif status[i] == "NVE":
                status[i], method[i] = "VAL", "VER"
        b.update(vals=new, status=status, method=method, author=author, reason=reason)
        b["run_id"] = pg.execute(
            "INSERT INTO vee_run (read_date, profile, version) VALUES (%s, %s, %s) RETURNING run_id",
            (d, profile, b["profile_version"])).fetchone()[0]
        ch.insert("vee_block", [[b[c] for c in COLUMNS]], column_names=COLUMNS)
        pg.execute("UPDATE vee_run SET status = 'done' WHERE run_id = %s", (b["run_id"],))
    return b["run_id"]
