"""Connections and schema setup. Settings come from the environment, then .env."""
import csv
import json
import os
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

import clickhouse_connect
import psycopg

HERE = Path(__file__).parent


def _setting(name, default=None):
    if name in os.environ:
        return os.environ[name]
    env = HERE.parent / ".env"
    if env.exists():
        for line in env.read_text().splitlines():
            key, _, value = line.partition("=")
            if key.strip() == name:
                return value.strip()
    if default is None:
        raise SystemExit(f"{name} is not set; copy .env.example to .env")
    return default


def database():
    return _setting("MDM_DATABASE", "mdm")


def postgres(name=None):
    return psycopg.connect(host=_setting("POSTGRES_HOST", "127.0.0.1"), user="mdm",
                           password=_setting("POSTGRES_PASSWORD"), dbname=name or database(),
                           autocommit=True)


def clickhouse(name=None):
    # Each client has its own session, which temporary tables need.
    return clickhouse_connect.get_client(host=_setting("CLICKHOUSE_HOST", "127.0.0.1"), username="mdm",
                                         password=_setting("CLICKHOUSE_PASSWORD"),
                                         database=name or database())


@contextmanager
def exclusive(pg):
    """Let only one load or VEE run work on this database at a time."""
    pg.execute("SELECT pg_advisory_lock(7463)")
    try:
        yield
    finally:
        pg.execute("SELECT pg_advisory_unlock(7463)")


def init(pg, ch):
    pg.execute((HERE / "postgres.sql").read_text())
    sql = "\n".join(l.split("--")[0] for l in (HERE / "clickhouse.sql").read_text().splitlines())
    for statement in filter(str.strip, sql.split(";")):
        ch.command(statement)
    for path in sorted((HERE / "profiles").glob("*.json")):
        p = json.loads(path.read_text())
        pg.execute("INSERT INTO vee_profile VALUES (%s, %s, %s) ON CONFLICT DO NOTHING",
                   (p["name"], p["version"], json.dumps(p)))
        stored = pg.execute("SELECT params FROM vee_profile WHERE name = %s AND version = %s",
                            (p["name"], p["version"])).fetchone()[0]
        if stored != p:
            raise SystemExit(f"{path.name} changed without a new version number")


def register_meters(pg, ch, path):
    """Add or update meters from a CSV, then copy the register to ClickHouse."""
    with open(path, newline="") as f:
        rows = list(csv.DictReader(f))
    with pg.transaction(), pg.cursor() as cur:
        cur.executemany(
            "INSERT INTO meter VALUES (%s, %s, %s) ON CONFLICT (meter_id) DO UPDATE SET "
            "service_class = excluded.service_class, max_demand_kw = excluded.max_demand_kw",
            [(r["meter"], r["service_class"], r["max_demand_kw"] or None) for r in rows])
        cur.executemany(
            "INSERT INTO meter_channel VALUES (%s, %s, %s, %s, %s) ON CONFLICT (meter_id, channel) DO UPDATE "
            "SET unit = excluded.unit, interval_min = excluded.interval_min, register_max = excluded.register_max",
            [(r["meter"], *c.split(":"), r["interval_min"], r["register_max"])
             for r in rows for c in r["channels"].split()])
    now = datetime.now(timezone.utc)
    channels = pg.execute(
        "SELECT meter_id, channel, unit, service_class, interval_min, register_max, "
        "coalesce(max_demand_kw, 0)::float FROM meter_channel JOIN meter USING (meter_id)").fetchall()
    ch.insert("meter_channel", [(*c, now) for c in channels],
              column_names=["meter_id", "channel", "unit", "service_class", "interval_min",
                            "register_max", "max_kw", "synced_at"])
    return len(rows), len(channels)


def register_accounts(pg, path):
    with open(path, newline="") as f:
        rows = [(r["account"], r["meter"], r["rate_class"], r["plan"], r["active_from"], r["active_to"] or None,
                 r.get("net_metering", "") == "yes") for r in csv.DictReader(f)]
    try:
        with pg.transaction(), pg.cursor() as cur:
            cur.executemany("INSERT INTO account VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (account_id) DO UPDATE SET "
                            "meter_id = excluded.meter_id, rate_class = excluded.rate_class, plan = excluded.plan, "
                            "active_from = excluded.active_from, active_to = excluded.active_to, net_metering = excluded.net_metering", rows)
    except psycopg.errors.ExclusionViolation as e:
        raise SystemExit(f"Nothing was saved: two accounts would have the same meter on the same days. {e.diag.message_detail}")
    return len(rows)


def load_prices(pg, path):
    """Hourly prices in $/kWh, including global adjustment. Hours are UTC-5, like the read day."""
    with open(path, newline="") as f:
        rows = [(r["date"], r["hour"], r["price"]) for r in csv.DictReader(f)]
    with pg.transaction(), pg.cursor() as cur:
        cur.executemany("INSERT INTO market_price VALUES (%s, %s, %s) ON CONFLICT (price_date, hour) DO UPDATE "
                        "SET price = excluded.price", rows)
    return len(rows)
