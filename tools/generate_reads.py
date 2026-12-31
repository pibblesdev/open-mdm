#!/usr/bin/env python3
"""Generate synthetic daily AMI files plus an answer key of injected faults.

File layout (CSV, one file per day, fixed UTC-5 all year so every day is 24 h):
  H,<format version>,<file date>
  D,<meter>,<channel>,<unit>,<interval min>,<start, ISO 8601>,<start register>,<end register>,<v1>,...,<vN>
  T,<number of D records>
An empty value is a missing interval. Registers are cumulative and roll over at
REGISTER_MAX. They always reflect true usage, even when interval values are faulty.

meters.csv is the meter register: what is installed, and which channels to expect.
The answer key must never be fed to the loader: it exists to score VEE.
Load shapes are plausible inventions, not calibrated to any real utility.
"""
import argparse
import csv
import math
import random
from datetime import date, timedelta
from pathlib import Path

REGISTER_MAX = 100_000
FAULTS = ("missing_intervals", "missing_channel_day", "spike", "stuck_zero",
          "negative", "duplicate_record")
RES_SHAPE = [.5, .4, .4, .4, .4, .5, .8, 1.0, .9, .8, .8, .8,
             .9, .8, .8, .9, 1.2, 1.6, 1.8, 1.7, 1.5, 1.3, 1.0, .7]


class Meter:
    def __init__(self, seed, kind, number):
        self.rng = random.Random(f"{seed}-{kind}-{number}")
        self.kind = kind
        self.id = f"{'R' if kind == 'res' else 'C'}{number:07d}"
        r = self.rng
        if kind == "res":
            self.interval, self.scale = 60, r.lognormvariate(-0.1, 0.45)
            self.solar = r.uniform(3, 8) if r.random() < 0.05 else 0.0
            self.channels = [("KWH_DEL", "KWH"), ("KWH_REC", "KWH")]
        else:
            self.interval, self.scale = 15, r.lognormvariate(2.5, 1.0)
            self.solar = self.scale * 1.5 if r.random() < 0.05 else 0.0
            self.channels = [("KWH_DEL", "KWH"), ("KWH_REC", "KWH"),
                             ("KVARH_DEL", "KVARH"), ("KVARH_REC", "KVARH")]
        self.registers = {c: r.randrange(REGISTER_MAX * 1000) for c, _ in self.channels}

    def day(self, d):
        """Return true usage per channel in integer thousandths of a unit."""
        r, hours = self.rng, self.interval / 60
        season = 1 + 0.3 * math.cos(4 * math.pi * (d.timetuple().tm_yday - 15) / 365)
        cloud = r.uniform(0.2, 1.0)
        out = {c: [] for c, _ in self.channels}
        for i in range(1440 // self.interval):
            h = i * hours
            if self.kind == "res":
                shape = RES_SHAPE[int(h)] * (1.1 if d.weekday() >= 5 else 1)
            else:
                shape = 1.0 if 7 <= h < 19 and d.weekday() < 5 else 0.35
            load = self.scale * shape * season * r.uniform(0.7, 1.3)
            sun = self.solar * cloud * max(0, math.sin(math.pi * (h - 6) / 12)) if 6 < h < 18 else 0
            net = load - sun
            out["KWH_DEL"].append(round(max(net, 0) * hours * 1000))
            out["KWH_REC"].append(round(max(-net, 0) * hours * 1000))
            if self.kind == "com":
                kvar = load * r.uniform(-0.03, 0.4)
                out["KVARH_DEL"].append(round(max(kvar, 0) * hours * 1000))
                out["KVARH_REC"].append(round(max(-kvar, 0) * hours * 1000))
        return out


def fmt(n):
    return "" if n is None else f"{n / 1000:.3f}"


def inject(rng, fault, values):
    """Return (faulty values, first interval affected, count affected)."""
    n = len(values)
    v = list(values)
    if fault == "missing_intervals":
        count = rng.randint(1, n // 4)
    elif fault == "stuck_zero":
        count = rng.randint(n // 4, n // 2)
    else:
        count = 1
    start = rng.randrange(n - count + 1)
    for i in range(start, start + count):
        if fault == "missing_intervals":
            v[i] = None
        elif fault == "stuck_zero":
            v[i] = 0
        elif fault == "spike":
            v[i] = max(values) * rng.randint(20, 100) + 1000
        elif fault == "negative":
            v[i] = -max(v[i], 100)
    return v, start + 1, count


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--start", type=date.fromisoformat, default=date(2026, 12, 1))
    p.add_argument("--days", type=int, default=1)
    p.add_argument("--residential", type=int, default=40_000)
    p.add_argument("--commercial", type=int, default=4_000)
    p.add_argument("--fault-rate", type=float, default=0.01, help="share of meter-days with a fault")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--out", type=Path, default=Path("data"))
    a = p.parse_args()

    raw, key = a.out / "raw", a.out / "answer_key"
    raw.mkdir(parents=True, exist_ok=True)
    key.mkdir(parents=True, exist_ok=True)
    faults = random.Random(f"{a.seed}-faults")
    meters = [Meter(a.seed, "res", i + 1) for i in range(a.residential)]
    meters += [Meter(a.seed, "com", i + 1) for i in range(a.commercial)]

    with (a.out / "meters.csv").open("w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["meter", "service_class", "interval_min", "register_max", "max_demand_kw", "channels"])
        for m in meters:
            # Commercial limits stand in for the service size a utility has on file.
            limit = max(5, math.ceil(m.scale * 3)) if m.kind == "com" else ""
            w.writerow([m.id, "residential" if m.kind == "res" else "commercial", m.interval,
                        REGISTER_MAX, limit, " ".join(f"{c}:{u}" for c, u in m.channels)])

    for d in (a.start + timedelta(days=n) for n in range(a.days)):
        records = 0
        path = raw / f"reads_{d:%Y%m%d}.csv"
        with path.open("w", newline="") as f, (key / f"faults_{d:%Y%m%d}.csv").open("w", newline="") as k:
            w, kw = csv.writer(f, lineterminator="\n"), csv.writer(k, lineterminator="\n")
            w.writerow(["H", "1", d])
            kw.writerow(["meter", "channel", "event", "first_interval", "interval_count", "true_values"])
            for m in meters:
                usage = m.day(d)
                fault = faults.choice(FAULTS) if faults.random() < a.fault_rate else None
                for channel, unit in m.channels:
                    values = usage[channel]
                    begin = m.registers[channel]
                    total = begin + sum(values)
                    end = m.registers[channel] = total % (REGISTER_MAX * 1000)
                    if total != end:
                        kw.writerow([m.id, channel, "register_rollover", "", "", ""])
                    copies = 1
                    if fault and channel == "KWH_DEL":
                        first, count, truth = 1, len(values), " ".join(map(fmt, values))
                        if fault == "missing_channel_day":
                            copies = 0
                        elif fault == "duplicate_record":
                            copies = 2
                        else:
                            values, first, count = inject(faults, fault, values)
                        kw.writerow([m.id, channel, fault, first, count, truth])
                    row = ["D", m.id, channel, unit, m.interval, f"{d}T00:00:00-05:00",
                           fmt(begin), fmt(end), *map(fmt, values)]
                    for _ in range(copies):
                        w.writerow(row)
                        records += 1
            w.writerow(["T", records])
        print(f"{path}: {records:,} records, {path.stat().st_size / 1e6:.1f} MB")


if __name__ == "__main__":
    main()
