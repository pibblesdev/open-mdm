"""Small cases with answers worked out by hand. Needs the databases running."""
import os
import uuid
from datetime import date, timedelta

import pytest

from openmdm import db, load, vee

DAY = timedelta(days=1)
D = date(2026, 6, 10)   # a Wednesday
FLAT = [1.0] * 24


@pytest.fixture
def mdm(tmp_path, monkeypatch):
    name = "mdm_test_" + uuid.uuid4().hex[:8]
    admin_pg, admin_ch = db.postgres("mdm"), db.clickhouse("mdm")
    admin_pg.execute(f"CREATE DATABASE {name}")
    admin_ch.command(f"CREATE DATABASE {name}")
    pg, ch = db.postgres(name), db.clickhouse(name)
    try:
        db.init(pg, ch)
        yield Mdm(pg, ch, tmp_path)
    finally:
        pg.close()
        ch.close()
        admin_pg.execute(f"DROP DATABASE {name} WITH (FORCE)")
        admin_ch.command(f"DROP DATABASE {name}")


class Mdm:
    def __init__(self, pg, ch, tmp):
        self.pg, self.ch, self.tmp, self.files = pg, ch, tmp, 0
        self.meters("R1,residential,60,100000,,KWH_DEL:KWH")

    def meters(self, *rows):
        path = self.tmp / "meters.csv"
        path.write_text("\n".join(["meter,service_class,interval_min,register_max,max_demand_kw,channels", *rows]))
        db.register_meters(self.pg, self.ch, path)

    def load(self, d, *records, trailer=None):
        """records: (values, start register, end register), with optional meter and channel."""
        lines = [f"H,1,{d}"]
        for vals, start, end, *who in records:
            meter, channel, unit = who or ("R1", "KWH_DEL", "KWH")
            v = ",".join("" if x is None else f"{x:.3f}" for x in vals)
            lines.append(f"D,{meter},{channel},{unit},{1440 // len(vals)},{d}T00:00:00-05:00,{start:.3f},{end:.3f},{v}")
        lines.append(f"T,{len(records) if trailer is None else trailer}")
        self.files += 1
        path = self.tmp / f"{self.files}.csv"
        path.write_text("\n".join(lines) + "\n")
        return load.load_file(self.pg, self.ch, path)

    def history(self, vals=FLAT, days=7, profile="strict"):
        for i in range(days, 0, -1):
            self.load(D - i * DAY, (vals, 1000 - i * sum(vals), 1000 - (i - 1) * sum(vals)))
            vee.run(self.pg, self.ch, D - i * DAY, profile)

    def vee(self, d=D, profile="strict"):
        vee.run(self.pg, self.ch, d, profile)
        return self.block(d, profile)

    def block(self, d=D, profile="strict"):
        v, s, m, f = self.ch.query(
            "SELECT vals, status, method, fail FROM vee_block WHERE read_date = {d:Date} AND profile = {p:String} "
            "ORDER BY run_id DESC LIMIT 1", parameters={"d": d, "p": profile}).result_rows[0]
        return [None if x is None else float(x) for x in v], s, m, f


def put(vals, **changes):
    out = list(vals)
    for k, x in changes.items():
        out[int(k[1:])] = x
    return out


def test_clean_day_is_validated(mdm):
    mdm.load(D, (FLAT, 0, 24))
    vals, status, _, fail = mdm.vee()
    assert vals == FLAT and set(status) == {"VAL"} and set(fail) == {0}


def test_register_rollover_is_not_a_fault(mdm):
    mdm.load(D, (FLAT, 99990, 14))
    assert set(mdm.vee()[1]) == {"VAL"}


def test_gap_is_estimated_and_scaled_to_the_register(mdm):
    mdm.history()
    # Two hours missing; the register says they used 5 kWh between them.
    mdm.load(D, (put(FLAT, h3=None, h4=None), 1000, 1027))
    vals, status, method, fail = mdm.vee()
    assert vals[3:5] == [2.5, 2.5] and sum(vals) == 27
    assert status[3:5] == ["EST", "EST"] and method[3:5] == ["ESC", "ESC"] and fail[3:5] == [4, 4]
    assert status.count("VAL") == 22


def test_estimates_add_up_exactly_after_rounding(mdm):
    mdm.history()
    mdm.load(D, (put(FLAT, h1=None, h2=None, h3=None), 1000, 1022))   # 1 kWh over 3 hours
    vals = mdm.vee()[0]
    assert round(sum(vals[1:4]), 3) == 1.0


def test_same_weekday_beats_a_closer_day(mdm):
    mdm.history(days=6)
    # Last Wednesday had a different shape, and is the only same weekday.
    shape = put(FLAT, h3=2.5)   # below the spike ratio, so it stays usable
    mdm.load(D - 7 * DAY, (shape, 500, 525.5))
    vee.run(mdm.pg, mdm.ch, D - 7 * DAY)
    mdm.load(D, (put(FLAT, h3=None, h4=None), 1000, 1025.5))
    assert mdm.vee()[0][3:5] == [2.5, 1.0]


def test_gap_without_history_needs_a_person(mdm):
    mdm.load(D, (put(FLAT, h3=None), 0, 24))
    vals, status, _, _ = mdm.vee()
    assert vals[3] is None and status[3] == "NVE"


def test_spike_the_register_disagrees_with_is_estimated(mdm):
    mdm.history()
    mdm.load(D, (put(FLAT, h5=12.0), 1000, 1024))
    vals, status, _, fail = mdm.vee()
    assert vals == FLAT and status[5] == "EST" and fail[5] & 1


def test_spike_the_register_confirms_goes_to_review(mdm):
    mdm.history()
    mdm.load(D, (put(FLAT, h5=12.0), 1000, 1035))
    vals, status, _, _ = mdm.vee()
    assert vals[5] == 12.0 and status[5] == "NVE" and status.count("VAL") == 23


def test_negative_and_stuck_zeros_are_estimated(mdm):
    mdm.history()
    mdm.load(D, (put(FLAT, h5=-4.0), 1000, 1024))
    vals, status, _, fail = mdm.vee()
    assert vals == FLAT and status[5] == "EST" and fail[5] & 8
    mdm.load(D + DAY, ([0.0] * 6 + [1.0] * 18, 1024, 1048))
    vals, status, _, fail = mdm.vee(D + DAY)
    assert vals == FLAT and status[:6] == ["EST"] * 6 and fail[0] & 16


def test_real_zero_usage_is_left_alone(mdm):
    mdm.load(D, ([0.0] * 24, 50, 50))
    assert set(mdm.vee()[1]) == {"VAL"}


def test_unexplained_sum_failure_holds_the_whole_day(mdm):
    mdm.history()
    mdm.load(D, (FLAT, 1000, 1030))
    _, status, _, fail = mdm.vee()
    assert set(status) == {"NVE"} and set(fail) == {2}


def test_ontario_profile_flags_but_still_bills(mdm):
    mdm.load(D, (put(FLAT, h5=20.0), 1000, 1024))
    vals, status, _, fail = mdm.vee(profile="ontario")
    assert vals[5] == 20.0 and set(status) == {"VAL"} and fail[5] == 64 + 2 and fail[0] == 2


def test_missing_day_waits_then_settles_from_the_next_read(mdm):
    mdm.history()
    mdm.meters("R1,residential,60,100000,,KWH_DEL:KWH", "R2,residential,60,100000,,KWH_DEL:KWH")
    other = (FLAT, 0, 24, "R2", "KWH_DEL", "KWH")
    mdm.load(D, other)
    vee.run(mdm.pg, mdm.ch, D)
    count = lambda: dict(mdm.ch.query("SELECT s, count() FROM intervals(profile='strict', from={d:Date}, to={d:Date}) "
                                      "ARRAY JOIN [status] AS s WHERE meter_id = 'R1' GROUP BY s",
                                      parameters={"d": D}).result_rows)
    assert count() == {"NE": 24}
    mdm.load(D + DAY, (FLAT, 1048, 1072))   # 48 kWh passed while it was silent
    vee.run(mdm.pg, mdm.ch, D + DAY)
    assert count() == {"EST": 24}
    assert float(mdm.ch.command("SELECT sum(value) FROM intervals(profile='strict', from='2026-06-10', to='2026-06-10') "
                                "WHERE meter_id = 'R1'")) == 48


def test_loading_twice_and_duplicates_change_nothing(mdm):
    first = mdm.load(D, (FLAT, 0, 24), (FLAT, 0, 24))
    assert first["issues"] == {"duplicate_record": 1}
    assert mdm.load(D, (FLAT, 0, 24), (FLAT, 0, 24))["skipped"]
    assert mdm.ch.command("SELECT count() FROM raw_block") == 1


def test_corrected_file_wins_and_history_is_kept(mdm):
    mdm.load(D, (FLAT, 0, 24))
    mdm.vee()
    mdm.load(D, ([2.0] * 24, 0, 48))
    assert mdm.vee()[0] == [2.0] * 24
    assert mdm.ch.command("SELECT count() FROM vee_block") == 2


def test_bad_records_are_set_aside(mdm):
    result = mdm.load(D, (FLAT, 0, 24), (FLAT, 1, 25), (FLAT, 0, 24, "NOPE", "KWH_DEL", "KWH"))
    assert result["issues"] == {"conflicting_records": 1, "unknown_channel": 1}
    assert mdm.ch.command("SELECT count() FROM raw_block") == 0


def test_truncated_file_is_refused(mdm):
    with pytest.raises(ValueError, match="trailer"):
        mdm.load(D, (FLAT, 0, 24), trailer=2)
    assert mdm.pg.execute("SELECT count(*) FROM file_load").fetchone()[0] == 0


def test_interrupted_load_is_invisible(mdm):
    mdm.load(D, (FLAT, 0, 24))
    mdm.ch.command("INSERT INTO raw_block SELECT read_date, meter_id, channel, 999, interval_min, start_reg, end_reg, "
                   "arrayMap(x -> x * 9, vals) FROM raw_block")
    assert mdm.vee()[0] == FLAT


def test_fourteen_idle_days_are_flagged(mdm):
    for i in range(13, -1, -1):
        mdm.load(D - i * DAY, ([0.0] * 24, 50, 50))
    vee.run(mdm.pg, mdm.ch, D - DAY)
    assert set(mdm.block(D - DAY)[3]) == {0}
    vals, status, _, fail = mdm.vee()
    assert set(status) == {"VAL"} and set(fail) == {256}


def test_ontario_holidays():
    assert vee.holidays(2026) == {date(2026, *x) for x in [
        (1, 1), (2, 16), (4, 3), (5, 18), (7, 1), (9, 7), (10, 12), (12, 25), (12, 26)]}
