# open-mdm

**Alpha: for trying out, not for real customers.** What's left is in [TODO.md](TODO.md).

Open-source meter data management for utilities, built around Ontario's rules. File loading, VEE,
read review, accounts and billing work. There is no IESO export yet, and nothing here has been certified for real billing.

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

python3 tools/generate_accounts.py                                # synthetic accounts and market prices
.venv/bin/python -m openmdm accounts data/accounts.csv
.venv/bin/python -m openmdm prices data/market_prices.csv
.venv/bin/python -m openmdm bill 2026-11-28 2026-12-27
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
- Rates are in `openmdm/tariffs`, each with its source and dates. Loaded rates can't be edited, only superseded.
- Bills are never changed. Billing a period again creates a correction for any account whose reads or rates changed,
  and `bill_read` records which version of each read was used. An account that can't be billed correctly is held with a reason.
- A period can cross rate and season changes: each hour of use gets the rate in force that day.
- The Accounts page records moves and changes of price plan, rate class or net metering, and logs who made each one. The `accounts`
  and `changes` commands do the same from CSV files, with the columns `account,meter,rate_class,plan,active_from,active_to,net_metering`
  and `account,received,starts,plan,rate_class,net_metering`.
- In a move, each account is billed only for its own days. If the period was already billed, you are told which one to run again: that
  corrects the old customer's bill, or cancels it if the account had already closed. A meter can't have two accounts on the same day.
- Changes of plan, rate class and net metering are dated and apply from the start of a billing period, so older bills keep their terms.
  A price plan choice starts with the first period at least ten business days after the notice, or from an earlier date you give
  (Ontario Energy Board, Standard Supply Service Code, 3.5.4). A rate class change the utility starts needs written notice at least
  one billing cycle ahead, and normally only one is allowed per calendar year (Distribution System Code, 2.5). That isn't enforced.
- The Bills page and the `no-account` command list power used while a meter had no account, so vacant properties aren't missed.
- Net metering follows [O. Reg. 541/05](https://www.ontario.ca/laws/regulation/050541), section 8. Credits cover usage charges but not
  fixed ones, carry forward, and expire after 12 months. If a correction changes the balance carried forward, the run says which
  period to bill again.

## Known gaps

- Every user can review every read and change every account: there are no roles, second approvals, or limits on sign-in attempts.
- The Ontario profile follows Issue 1.0 (2008) of the IESO standard. Check it against the current issue.
- One set of residential defaults is used for every meter, except that maximum demand can be set per meter.
- Meter flags (outage, test mode, overflow, reset), linear interpolation, class load profiles, meter changes
  and transformer multipliers are not supported yet.
- When a meter is silent for several days in a row, those days are estimated without register scaling.
- All days are 24 hours at UTC-5.
- Billing doesn't yet handle retailer contracts, Class A customers, EV charging station rates or single-register net meters.
  Billing runs start from the command line.
  The included delivery rates end on December 31, 2027, and electricity prices run from November 1, 2026 to October 31, 2027.
- These billing rules are our assumptions and need a utility's confirmation:
  - 28 to 33 days counts as one month, and other periods are prorated by 30 days. An account open for part of a period pays
    monthly and demand charges, and gets a tier limit, for its share of the days.
  - When a rate changes partway, monthly and demand charges are shared by days, and demand is the whole period's peak. Tier limits
    are weighted by days, then shared in proportion to use. If the rebate changes, the subtotal is shared by each part's charges.
  - Demand is the highest single interval in kW, not kVA.
  - Every residential and small business account gets the Ontario Electricity Rebate.
  - HST and the rebate apply after net metering credits. On tiered prices, power sent has its own tier limit.
  - Days run midnight to midnight at UTC-5, while prices follow local time.

## Licence

Copyright (C) 2026 Pibbles

This program is free software: you can redistribute it and/or modify it under the terms of the GNU Affero General Public
License as published by the Free Software Foundation, either version 3 of the License, or (at your option) any later version.
It comes with no warranty. See [LICENSE](LICENSE).
