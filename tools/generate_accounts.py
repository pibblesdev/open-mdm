#!/usr/bin/env python3
"""Make synthetic accounts and hourly market prices to go with data/meters.csv. All of it is invented."""
import argparse
import csv
import math
import random
from datetime import date, timedelta
from pathlib import Path

from generate_reads import Meter

p = argparse.ArgumentParser(description=__doc__)
p.add_argument("--start", type=date.fromisoformat, default=date(2026, 11, 1))
p.add_argument("--days", type=int, default=61)
p.add_argument("--seed", type=int, default=1, help="the seed given to generate_reads.py")
p.add_argument("--data", type=Path, default=Path("data"))
a = p.parse_args()
rng = random.Random(1)

with (a.data / "meters.csv").open() as f, (a.data / "accounts.csv").open("w", newline="") as out:
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["account", "meter", "rate_class", "plan", "active_from", "active_to", "net_metering"])
    for i, m in enumerate(csv.DictReader(f), 1):
        plan = rng.choices(["tou", "tiered", "ulo"], [85, 10, 5])[0]
        if m["service_class"] == "residential":
            rate_class = "residential"
        elif float(m["max_demand_kw"]) < 90:   # the generator's limit is about 1.8 times real peak demand
            rate_class = "gs_lt_50"
        else:
            rate_class, plan = "gs_50_4999", "market"
        solar = Meter(a.seed, "res" if m["meter"][0] == "R" else "com", int(m["meter"][1:])).solar
        w.writerow([f"A{i:07d}", m["meter"], rate_class, plan, "2026-01-01", "", "yes" if solar else ""])

with (a.data / "market_prices.csv").open("w", newline="") as out:
    w = csv.writer(out, lineterminator="\n")
    w.writerow(["date", "hour", "price"])
    for n in range(a.days):
        for h in range(24):
            w.writerow([a.start + timedelta(days=n), h, f"{0.105 + 0.025 * math.sin(math.pi * (h - 8) / 12) + rng.uniform(-.01, .01):.5f}"])
print("wrote accounts.csv and market_prices.csv")
