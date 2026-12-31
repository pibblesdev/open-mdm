import argparse
import time
from datetime import date, timedelta

from . import db, load, vee


def main():
    p = argparse.ArgumentParser(prog="openmdm")
    sub = p.add_subparsers(dest="command", required=True)
    sub.add_parser("init", help="create the tables and VEE profiles")
    sub.add_parser("meters", help="add or update meters from a CSV").add_argument("file")
    sub.add_parser("load", help="load daily meter files").add_argument("files", nargs="+")
    v = sub.add_parser("vee", help="validate and estimate one or more days")
    v.add_argument("start", type=date.fromisoformat)
    v.add_argument("end", type=date.fromisoformat, nargs="?")
    v.add_argument("--profile", default="strict")
    a = p.parse_args()

    pg, ch = db.postgres(), db.clickhouse()
    if a.command == "init":
        db.init(pg, ch)
    elif a.command == "meters":
        print("%d meters, %d channels" % db.register_meters(pg, ch, a.file))
    elif a.command == "load":
        for path in a.files:
            print(load.load_file(pg, ch, path), flush=True)
    else:
        d = a.start
        while d <= (a.end or a.start):
            began = time.time()
            print(d, a.profile, vee.run(pg, ch, d, a.profile), f"{time.time() - began:.1f}s", flush=True)
            d += timedelta(days=1)


if __name__ == "__main__":
    main()
