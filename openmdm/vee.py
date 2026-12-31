"""Validation and estimation, run as set-based queries over a whole day of blocks.

Follows the IESO VEE Standard for the Ontario Smart Metering System (Issue 1.0),
with stricter handling switched on by the profile. "hold" means a suspect read
can't be billed until it has been estimated or reviewed.
"""
from datetime import date, timedelta

from .db import exclusive

DAY = timedelta(days=1)

# Every expected channel for the day, with its checks. A channel that sent
# nothing gets a block of nulls, bounded by its neighbours' register reads.
VALIDATE = """
CREATE TEMPORARY TABLE checked AS
WITH
  cur AS (SELECT * FROM raw_block WHERE read_date = {d:Date} AND has({loads:Array(UInt64)}, load_id)
          ORDER BY load_id DESC LIMIT 1 BY meter_id, channel),
  before AS (SELECT meter_id, channel, load_id, end_reg FROM raw_block
             WHERE read_date = {d:Date} - 1 AND has({loads:Array(UInt64)}, load_id)
             ORDER BY load_id DESC LIMIT 1 BY meter_id, channel),
  after AS (SELECT meter_id, channel, load_id, start_reg FROM raw_block
            WHERE read_date = {d:Date} + 1 AND has({loads:Array(UInt64)}, load_id)
            ORDER BY load_id DESC LIMIT 1 BY meter_id, channel),
  later AS (SELECT DISTINCT meter_id, channel, 1 AS found FROM raw_block
            WHERE read_date > {d:Date} AND read_date <= {d:Date} + {max_days:UInt32}
              AND has({loads:Array(UInt64)}, load_id)),
  siblings AS (SELECT meter_id, anyIf(vals, channel = 'KVARH_DEL') AS kvarh,
                      anyIf(vals, channel = 'KWH_REC') AS received FROM cur GROUP BY meter_id),
  idle AS (SELECT meter_id FROM (
               SELECT meter_id, read_date, vals FROM raw_block
               WHERE read_date > {d:Date} - {zero_days:UInt32} AND read_date <= {d:Date}
                 AND channel = 'KWH_DEL' AND has({loads:Array(UInt64)}, load_id)
               ORDER BY load_id DESC LIMIT 1 BY read_date, meter_id)
           GROUP BY meter_id
           HAVING count() = {zero_days:UInt32} AND NOT max(arrayExists(x -> x IS NULL OR x != 0, vals))),
  base AS (
    SELECT mc.meter_id AS meter_id, mc.channel AS channel, mc.interval_min AS interval_min,
           mc.register_max AS register_max, cur.load_id AS load_id,
           intDiv(1440, mc.interval_min) AS n,
           if(mc.max_kw > 0, mc.max_kw, {max_kw:Float64}) * mc.interval_min / 60 AS max_value,
           cur.load_id > 0 AS present,
           if(present, cur.vals, arrayWithConstant(n, CAST(NULL, 'Nullable(Decimal(18, 3))'))) AS vals,
           multiIf(present, toNullable(cur.start_reg), before.load_id > 0, before.end_reg, NULL) AS start_reg,
           multiIf(present, toNullable(cur.end_reg), after.load_id > 0, after.start_reg, NULL) AS end_reg,
           later.found = 1 AS has_later,
           arrayMap(x -> toFloat64(ifNull(x, 0)), vals) AS f,
           arrayMap(x -> x IS NULL, vals) AS missing,
           arrayReverseSort(arrayMap(x -> toFloat64(assumeNotNull(x)), arrayFilter(x -> x IS NOT NULL, vals))) AS ranked,
           mc.unit = 'KWH' AS is_kwh,
           if(mc.channel = 'KWH_DEL' AND length(siblings.kvarh) = n AND length(siblings.received) = n,
              arrayMap((x, m, q, r) -> NOT m AND x = 0 AND ifNull(r, 1) = 0 AND ifNull(q, 0) > {kvarh_min:Float64},
                       f, missing, siblings.kvarh, siblings.received),
              arrayWithConstant(n, 0)) AS kvarh_only,
           mc.channel = 'KWH_DEL' AND mc.meter_id IN (SELECT meter_id FROM idle) AS long_idle
    FROM (SELECT * FROM meter_channel FINAL) AS mc
    LEFT JOIN cur ON cur.meter_id = mc.meter_id AND cur.channel = mc.channel
    LEFT JOIN before ON before.meter_id = mc.meter_id AND before.channel = mc.channel
    LEFT JOIN after ON after.meter_id = mc.meter_id AND after.channel = mc.channel
    LEFT JOIN later ON later.meter_id = mc.meter_id AND later.channel = mc.channel
    LEFT JOIN siblings ON siblings.meter_id = mc.meter_id
    WHERE {everything:Bool} OR (mc.meter_id, mc.channel) IN (SELECT meter_id, channel FROM pending)
  ),
  tested AS (
    SELECT *,
           start_reg IS NOT NULL AND end_reg IS NOT NULL AS has_reg,
           -- Registers roll over to zero, so a drop means it wrapped around.
           if(has_reg, toFloat64(assumeNotNull(end_reg) - assumeNotNull(start_reg))
                       + if(assumeNotNull(end_reg) < assumeNotNull(start_reg), toFloat64(register_max), 0), 0) AS used,
           NOT has(missing, 1) AS complete,
           has_reg AND complete AND abs(arraySum(f) - used) > {sum_kwh:Float64} AS sum_fail,
           has_reg AND complete AND NOT sum_fail AS sum_ok,
           arrayMap(x -> x > max_value, f) AS over,
           arrayMap(x -> x < 0 AND {act_negative:String} != 'off', f) AS negative,
           is_kwh AND length(ranked) >= 3 AND ranked[1] <= max_value
             AND ranked[1] > {spike_min:Float64} AND ranked[3] > {spike_third_min:Float64}
             AND (ranked[1] - ranked[3]) / ranked[3] > {spike_ratio:Float64} AS has_spike,
           arrayMap(x -> has_spike AND x = ranked[1], f) AS spike,
           arrayCumSum(arrayMap(x -> x != 0, f)) AS seen_nonzero,
           -- A run of zeros is only suspicious when the register says energy was used.
           {act_zero_run:String} != 'off' AND sum_fail AND NOT has_spike
             AND NOT has(over, 1) AND NOT has(negative, 1) AS check_zeros,
           if(check_zeros,
              arrayMap((x, c) -> x = 0 AND arrayCount((y, k) -> y = 0 AND k = c, f, seen_nonzero)
                                          >= {zero_hours:Float64} * 60 / interval_min, f, seen_nonzero),
              arrayWithConstant(n, 0)) AS zero_run
    FROM base
  )
SELECT meter_id, channel, load_id, interval_min, start_reg, end_reg, vals, n, max_value, has_reg, used,
       present, has_later,
       arrayMap((m, o, s, g, z, q) -> toUInt16(s + 2 * sum_fail + 4 * m + 8 * g + 16 * z + 32 * q + 64 * o + 256 * long_idle),
                missing, over, spike, negative, zero_run, kvarh_only) AS fail,
       -- Reads to replace with an estimate.
       arrayMap((m, o, s, g, z) -> m OR (g AND {act_negative:String} = 'hold')
                    OR (o AND {act_max:String} = 'hold' AND NOT sum_ok)
                    OR (s AND {act_spike:String} = 'hold' AND NOT sum_ok)
                    OR (z AND {act_zero_run:String} = 'hold'),
                missing, over, spike, negative, zero_run) AS bad,
       -- Reads only a person can settle: a spike the register agrees with, or a
       -- sum check failure with no interval to blame.
       arrayMap((s, b) -> NOT b AND ((s AND {act_spike:String} = 'hold')
                                     OR (sum_fail AND {act_sum:String} = 'hold' AND NOT has(bad, 1))),
                spike, bad) AS review
FROM tested
"""

# Profile for each block that needs estimates: up to N same weekdays, else like days.
PROFILE = """
CREATE TEMPORARY TABLE typical AS
WITH
  need AS (SELECT meter_id, channel FROM checked WHERE has(bad, 1)),
  history AS (SELECT meter_id, channel, read_date, vals, status FROM vee_block
              WHERE profile = {profile:String}
                AND read_date BETWEEN {d:Date} - {oldest:UInt32} AND {d:Date} + {newest:UInt32} AND read_date != {d:Date}
                AND (meter_id, channel) IN (SELECT meter_id, channel FROM need)
              ORDER BY run_id DESC LIMIT 1 BY read_date, meter_id, channel),
  candidates AS (
    SELECT meter_id, channel, transform(read_date, {cal_days:Array(Date)}, {cal_kinds:Array(UInt8)}, 0) AS kind,
           groupArray((kind = {kind:UInt8},
                       2 * abs(dateDiff('day', {d:Date}, read_date)) + (read_date > {d:Date}), vals)) AS days
    FROM history
    WHERE NOT arrayExists(s -> s != 'VAL', status) AND (kind >= 6) = ({kind:UInt8} >= 6)
    GROUP BY meter_id, channel, kind
  ),
  merged AS (SELECT meter_id, channel, groupArrayArray(days) AS days FROM candidates GROUP BY meter_id, channel)
SELECT meter_id, channel,
       arrayExists(x -> x.1, days) AS same,
       arraySlice(arraySort(x -> x.2, arrayFilter(x -> x.1 OR NOT same, days)), 1, {number:UInt32}) AS best,
       arrayMap(i -> arrayAvg(arrayMap(b -> toFloat64(ifNull(b.3[i], 0)), best)), range(1, length(best[1].3) + 1)) AS shape
FROM merged
"""

# Scale to the register where possible. Rounding is cumulative, in thousandths,
# so the estimates add up to exactly what the register says is left.
FINISH = """
INSERT INTO vee_block (profile, read_date, meter_id, channel, run_id, profile_version, load_id, interval_min,
                       start_reg, end_reg, vals, status, method, fail)
WITH
  joined AS (
    SELECT c.*, t.shape AS shape, has(bad, 1) AS needs, length(shape) = n AS has_shape,
           used - arraySum(arrayMap((v, b) -> if(b, 0, toFloat64(ifNull(v, 0))), vals, bad)) AS left,
           if(has_shape, arraySum(arrayMap((s, b) -> if(b, s, 0), shape, bad)), 0) AS shape_sum,
           multiIf(NOT needs, '',
                   NOT present AND NOT has_reg AND NOT has_later, if({waiting:Bool}, 'wait', 'none'),
                   NOT has_shape, 'none',
                   NOT has_reg, 'ESB',
                   left < -{sum_kwh:Float64}, 'none',
                   shape_sum = 0 AND left > 0.0005, 'none', 'ESC') AS how,
           if(how = 'ESC', if(shape_sum = 0, 0, greatest(left, 0) / shape_sum), 1) AS scale,
           if(how IN ('ESB', 'ESC'),
              arrayMap(x -> toInt64(round(x * 1000)), arrayCumSum(arrayMap((s, b) -> if(b, s * scale, 0), shape, bad))),
              arrayWithConstant(n, toInt64(0))) AS running,
           arrayDifference(arrayPushFront(running, 0)) AS steps,
           arrayMap(i -> steps[i + 1], range(1, n + 1)) AS estimate,
           how IN ('ESB', 'ESC') AND NOT arrayExists((e, b) -> b AND e / 1000 > max_value, estimate, bad) AS usable
    FROM checked AS c LEFT JOIN typical AS t ON t.meter_id = c.meter_id AND t.channel = c.channel
  )
SELECT {profile:String}, {d:Date}, meter_id, channel, {run:UInt64}, {version:UInt32}, load_id, interval_min, start_reg, end_reg,
       arrayMap((v, b, e) -> if(b AND usable, toNullable(CAST(toDecimal64(e, 3) / 1000, 'Decimal(18, 3)')), v), vals, bad, estimate),
       arrayMap((b, r) -> multiIf(b AND usable, 'EST', b AND how = 'wait', 'NE', b OR r, 'NVE', 'VAL'), bad, review),
       arrayMap(b -> if(b AND usable, how, ''), bad),
       fail
FROM joined
-- Never overwrite a person's decision, unless a newer file has replaced the read it was about.
WHERE (meter_id, channel, load_id) NOT IN (
    SELECT meter_id, channel, load_id FROM (
        SELECT meter_id, channel, load_id, author FROM vee_block
        WHERE profile = {profile:String} AND read_date = {d:Date}
        ORDER BY run_id DESC LIMIT 1 BY meter_id, channel) WHERE author != '')
"""

CURRENT = """(SELECT * FROM vee_block WHERE profile = {profile:String} AND read_date BETWEEN {a:Date} AND {b:Date}
              ORDER BY run_id DESC LIMIT 1 BY read_date, meter_id, channel)"""


def easter(year):
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    k = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * k) // 451
    month, day = divmod(h + k - 7 * m + 114, 31)
    return date(year, month, day + 1)


def civic_holiday(year):
    first = date(year, 8, 1)
    return first + timedelta(days=-first.weekday() % 7)


def holidays(year):
    """Ontario public holidays, which are estimated as Sundays."""
    def monday(month, nth):
        first = date(year, month, 1)
        return first + timedelta(days=(-first.weekday()) % 7 + 7 * (nth - 1))

    victoria = date(year, 5, 24)
    return {date(year, 1, 1), monday(2, 3), easter(year) - 2 * DAY, victoria - timedelta(days=victoria.weekday()),
            date(year, 7, 1), monday(9, 1), monday(10, 2), date(year, 12, 25), date(year, 12, 26)}


def day_kind(d):
    return 7 if d in holidays(d.year) else d.isoweekday()


def _process(ch, d, run_id, p, loads, waiting, only_pending):
    a = p["actions"]
    calendar = [d + timedelta(days=i) for i in range(-p["oldest_like_day"], p["newest_like_day"] + 1)]
    args = {
        "d": d, "loads": loads, "profile": p["name"], "version": p["version"], "run": run_id,
        "everything": not only_pending, "waiting": waiting, "max_days": p["max_estimation_days"],
        "max_kw": p["max_demand_kw"], "sum_kwh": p["sum_check_kwh"], "spike_min": p["spike_min_kwh"],
        "spike_third_min": p["spike_third_min_kwh"], "spike_ratio": p["spike_ratio"],
        "zero_days": p["zero_days"], "zero_hours": p["zero_run_hours"], "kvarh_min": p["kvarh_min"],
        "act_max": a["max_demand"], "act_spike": a["spike"], "act_sum": a["sum"],
        "act_negative": a["negative"], "act_zero_run": a["zero_run"],
        "oldest": p["oldest_like_day"], "newest": p["newest_like_day"], "number": p["number_like_days"],
        "kind": day_kind(d), "cal_days": calendar, "cal_kinds": [day_kind(x) for x in calendar],
    }
    for table in ("checked", "typical"):
        ch.command(f"DROP TEMPORARY TABLE IF EXISTS {table}")
    for sql in (VALIDATE, PROFILE, FINISH):
        ch.command(sql, parameters=args)


def run(pg, ch, d, profile="strict"):
    """Run VEE for one day, then settle earlier missing days that can now be estimated."""
    with exclusive(pg):
        row = pg.execute("SELECT params FROM vee_profile WHERE name = %s ORDER BY version DESC LIMIT 1",
                         (profile,)).fetchone()
        if not row:
            raise SystemExit(f"no VEE profile called {profile}")
        p = row[0]
        loaded = pg.execute("SELECT load_id, read_date FROM file_load WHERE status = 'loaded'").fetchall()
        if d not in {r[1] for r in loaded}:
            raise SystemExit(f"no meter file has been loaded for {d}")
        window = timedelta(days=p["max_estimation_days"])
        window_loads = lambda day: [i for i, r in loaded
                                    if day - timedelta(days=p["zero_days"]) <= r <= day + window]

        def process(day, only_pending):
            run_id = pg.execute("INSERT INTO vee_run (read_date, profile, version) VALUES (%s, %s, %s) RETURNING run_id",
                                (day, p["name"], p["version"])).fetchone()[0]
            _process(ch, day, run_id, p, window_loads(day), day + window > d, only_pending)
            pg.execute("UPDATE vee_run SET status = 'done' WHERE run_id = %s", (run_id,))

        ch.command("DROP TEMPORARY TABLE IF EXISTS pending")
        ch.command("CREATE TEMPORARY TABLE pending (meter_id String, channel String)")
        span = {"profile": profile, "a": d - window, "b": d - DAY}
        waiting = ch.query(f"SELECT DISTINCT read_date FROM {CURRENT} WHERE has(status, 'NE') ORDER BY read_date",
                           parameters=span).result_rows
        for (day,) in waiting:
            ch.command("TRUNCATE TABLE pending")
            ch.command(f"INSERT INTO pending SELECT meter_id, channel FROM {CURRENT} WHERE has(status, 'NE')",
                       parameters={"profile": profile, "a": day, "b": day})
            process(day, True)
        process(d, False)
    return summary(ch, d, profile)


def summary(ch, d, profile):
    rows = ch.query(f"SELECT s, count() FROM {CURRENT} ARRAY JOIN status AS s GROUP BY s ORDER BY s",
                    parameters={"profile": profile, "a": d, "b": d}).result_rows
    return dict(rows)
