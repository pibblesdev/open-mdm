#!/usr/bin/env python3
"""Score VEE results against the generator's answer key. Run from the project folder."""
import argparse
import csv
import sys
from collections import Counter, defaultdict
from datetime import date, timedelta
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
from openmdm import db, vee   # noqa: E402

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("start", type=date.fromisoformat)
p.add_argument("end", type=date.fromisoformat)
p.add_argument("--profile", default="strict")
p.add_argument("--data", type=Path, default=Path("data"))
a = p.parse_args()
ch = db.clickhouse()
result, errors = defaultdict(Counter), defaultdict(list)
clean, alarms, true_kwh = Counter(), Counter(), 0.0
d = a.start
while d <= a.end:
    key = {}
    with (a.data / "answer_key" / f"faults_{d:%Y%m%d}.csv").open() as f:
        for r in csv.DictReader(f):
            if r["event"] != "register_rollover":
                key[r["meter"], r["channel"]] = r["event"], [float(x) for x in r["true_values"].split()]
    span = {"profile": a.profile, "a": d, "b": d, "m": sorted({m for m, _ in key})}
    total = ch.command(f"SELECT count() FROM {vee.CURRENT}", parameters=span)
    rows = ch.query(f"SELECT meter_id, channel, vals, status, fail FROM {vee.CURRENT} WHERE has({{m:Array(String)}}, meter_id) "
                    "OR arrayExists(x -> x != 0, fail) OR arrayExists(x -> x != 'VAL', status)", parameters=span).result_rows
    clean["blocks"] += total - len(key)
    for meter, channel, vals, status, fail in rows:
        if (meter, channel) not in key:
            held = any(s not in ("VAL", "EST") for s in status)
            if held or any(fail) or "EST" in status:
                clean["held" if held else "flagged only"] += 1
                bits = 0
                for x in fail:
                    bits |= x
                alarms[bits] += 1
            continue
        event, truth = key.pop((meter, channel))
        billable = [s in ("VAL", "EST") for s in status]
        wrong = [i for i, (v, t) in enumerate(zip(vals, truth))
                 if status[i] == "VAL" and abs(float(v or 0) - t) > 0.0005]
        outcome = ("wrong value billable" if wrong else "held for review" if not all(billable)
                   else "estimated" if "EST" in status else "correct as loaded")
        result[event][outcome] += 1
        if outcome == "estimated":
            est = sum(float(v) for v in vals)
            errors[event].append((abs(est - sum(truth)), sum(abs(float(v) - t) for v, t in zip(vals, truth)), sum(truth)))
    for event, _ in key.values():
        result[event]["no block"] += 1
    d += timedelta(days=1)

print(f"{a.profile}, {a.start} to {a.end}")
for event in sorted(result):
    e = errors[event]
    note = ""
    if e:
        kwh = sum(x[2] for x in e)
        note = f"  daily total off {100 * sum(x[0] for x in e) / kwh:.2f}%, hourly placement off {100 * sum(x[1] for x in e) / 2 / kwh:.1f}%"
    print(f"  {event:20s} {sum(result[event].values()):6d}  {dict(result[event])}{note}")
print(f"  clean blocks {clean['blocks']:,}: {clean['held']} held, {clean['flagged only']} flagged only; by fail bits {dict(alarms)}")
