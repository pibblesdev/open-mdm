import argparse
import csv
import getpass
import sys
import time
from datetime import date, timedelta

from . import accounts, auth, billing, db, google, load, review, vee


def say_what_to_run_again(pg):
    for first, last, n in billing.periods_to_run_again(pg):
        print(f"{n} accounts changed in a period already billed. Run it again: bill {first} {last}")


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
    sub.add_parser("accounts", help="add or update accounts from a CSV").add_argument("file")
    sub.add_parser("changes", help="record changes of price plan, rate class or net metering from a CSV").add_argument("file")
    sub.add_parser("prices", help="load hourly market prices from a CSV").add_argument("file")
    b = sub.add_parser("bill", help="bill every account for a period")
    b.add_argument("start", type=date.fromisoformat)
    b.add_argument("end", type=date.fromisoformat)
    n = sub.add_parser("no-account", help="list power used while a meter had no account, as CSV")
    n.add_argument("start", type=date.fromisoformat)
    n.add_argument("end", type=date.fromisoformat)
    u = sub.add_parser("user", help="add a user, or change how they sign in")
    u.add_argument("username")
    u.add_argument("--google", metavar="EMAIL", help="let them sign in with this Google account, instead of setting a password")
    s = sub.add_parser("serve", help="run the web interface")
    s.add_argument("--host", default="127.0.0.1")
    s.add_argument("--port", type=int, default=8000)
    a = p.parse_args()

    if a.command == "serve":
        import uvicorn
        return uvicorn.run("openmdm.api:app", host=a.host, port=a.port)

    pg, ch = db.postgres(), db.clickhouse()
    if a.command == "init":
        db.init(pg, ch)
        billing.load_tariffs(pg)
    elif a.command == "meters":
        print("%d meters, %d channels" % db.register_meters(pg, ch, a.file))
    elif a.command == "load":
        for path in a.files:
            print(load.load_file(pg, ch, path), flush=True)
    elif a.command == "accounts":
        print(accounts.load_accounts(pg, a.file), "accounts")
        say_what_to_run_again(pg)
    elif a.command == "changes":
        for account, starts in accounts.load_changes(pg, a.file):
            print(f"{account}: from the first billing period starting on or after {starts}")
        say_what_to_run_again(pg)
    elif a.command == "no-account":
        rows = billing.without_account(pg, ch, a.start, a.end)
        out = csv.DictWriter(sys.stdout, ["meter_id", "first", "last", "kwh", "days_without_reads", "previous_account"], lineterminator="\n")
        out.writeheader()
        out.writerows(rows)
    elif a.command == "prices":
        print(db.load_prices(pg, a.file), "hourly prices")
    elif a.command == "bill":
        print(billing.run(pg, ch, a.start, a.end))
    elif a.command == "user" and a.google:
        google.allow(pg, a.username, a.google)
    elif a.command == "user":
        password = getpass.getpass("New password: ")
        if len(password) < 12 or password != getpass.getpass("Repeat it: "):
            raise SystemExit("Passwords must match and have at least 12 characters")
        auth.set_password(pg, a.username, password)
    else:
        d = a.start
        while d <= (a.end or a.start):
            began = time.time()
            print(d, a.profile, vee.run(pg, ch, d, a.profile), f"{time.time() - began:.1f}s", flush=True)
            d += timedelta(days=1)


if __name__ == "__main__":
    try:
        main()
    except review.Refused as e:
        raise SystemExit(e.message)
