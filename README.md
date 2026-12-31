# open-mdm

Open-source meter data management for utilities. Early development: file loading, VEE and the review screen
work; there is no billing or IESO export yet.

## Run it

```
cp .env.example .env            # then set both passwords
docker compose up -d --wait
python3 -m venv .venv && .venv/bin/pip install -r requirements.txt

python3 tools/generate_reads.py --start 2026-11-26 --days 35     # synthetic data
.venv/bin/python -m openmdm init
.venv/bin/python -m openmdm meters data/meters.csv
.venv/bin/python -m openmdm load data/raw/*.csv
.venv/bin/python -m openmdm vee 2026-11-26 2026-12-30             # add --profile ontario to compare
.venv/bin/python tools/score_vee.py 2026-12-10 2026-12-29
.venv/bin/python -m pytest
```

Then the web interface, which needs Node 20.19 or newer to build:

```
(cd web && npm ci && npm run build)
.venv/bin/python -m openmdm user YOUR_NAME      # asks for a password
.venv/bin/python -m openmdm serve               # http://localhost:8000
```

It only listens on this machine. To let others in, put it behind HTTPS and set `MDM_HTTPS=1`.

## How it works

- Postgres holds the meter register, file ledger, VEE profiles and run history. ClickHouse holds reads.
- Reads are stored one row per meter channel per day, with the intervals in an array. Rows are only added:
  the newest load or run is current, and older versions stay for audit.
- VEE profiles are in `openmdm/profiles`. Changing one requires a new version number.
- Statuses: `VAL` validated, `EST` estimated, `NVE` needs a person, `NE` waiting for the next read.
  Only `VAL` and `EST` may be billed.

- A review decision is saved as a new version with its author and reason. Rerunning VEE keeps it, unless a
  newer file has replaced that read.

## Known gaps

- Every user can review every read: there are no roles, second approvals, or limits on sign-in attempts.
- The Ontario profile follows Issue 1.0 (2008) of the IESO standard. Check it against the current issue.
- One set of residential defaults is used for every meter, except that maximum demand can be set per meter.
- Meter flags (outage, test mode, overflow, reset), linear interpolation, class load profiles, meter changes
  and transformer multipliers are not supported yet.
- When a meter is silent for several days in a row, those days are estimated without register scaling.
- All days are 24 hours at UTC-5.
