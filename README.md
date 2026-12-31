<img src="web/public/logo.svg" alt="" width="96">

# Open MDM

**Your electricity meter sends in a reading every hour. Open MDM checks those readings, repairs the bad ones and turns them into a bill.**

It's an open-source meter data management system (MDM): the software an electric utility runs between its smart meters and
its customers' bills. This one is built around Ontario's rules.

> **Alpha: for trying out, not for real customers.** All the meters, readings and customers here are made up. What's left to build is in [TODO.md](TODO.md).

![The Review page: a chart of one day's readings, with a suspicious one in orange waiting for a decision](docs/review.png)
*The system found a reading that looks wrong (orange) and is asking a person to decide. The green line is what's typical for that customer.*

## Why utilities need this

Someone used to visit your meter every month or two, and your bill was one number minus another. A smart meter reports
how much you used in every hour, and businesses are often measured every 15 minutes. That makes it possible to charge less
overnight and more at suppertime, but it creates two problems:

- **There's a lot of data.** 100,000 homes with hourly readings produce 2.4 million numbers a day, or almost 900 million a year.
- **Some of it is wrong.** Meters lose their connection, skip hours, or report impossible values. If nobody catches that,
  a customer gets a bill that's wrong.

## What it does

1. **Collects** the files of readings that meters produce, and keeps every version it receives.
2. **Checks** each reading. Is an hour missing? Is there a sudden spike? Do the hours add up to what the meter's own running total says?
3. **Fills the gaps** with an estimate based on the same customer's use on similar days, and labels it as an estimate.
4. **Asks a person** when it can't settle a problem by itself. Staff see the reading on a chart, make a decision and give a reason.
5. **Calculates the bill**, including time-of-use or tiered prices, delivery charges, tax and rebates. It also handles people
   moving in or out, changing price plans, or sending solar power back to the grid.

![The Bills page: one customer's bill, broken down into electricity, delivery and other charges](docs/bills.png)
*A finished bill, with every charge explained. All the customers here are made up.*

Steps 2 to 4 are known in the industry as **VEE: validation, estimation and editing**. They're the heart of the system.

**For example:** a meter goes quiet from 5 to 8 p.m. When it reconnects, its running total shows that 6 kWh (kilowatt-hours, the unit
electricity is sold in) were used in those three hours. Open MDM looks at the customer's usual evenings and shares the 6 kWh
across the three hours in the same pattern. The day still adds up exactly, and each hour's share is charged at that hour's price.

## What makes it trustworthy

- **Readings and bills are never overwritten.** Corrections are added as new versions, so you can always see what a bill was based on, and who changed what.
- **Doubtful readings don't get billed.** With the default settings, a suspicious reading waits until it's been estimated or a person has reviewed it.
- **The math is checked against published examples.** For three types of customer, it matches the sample bills published by
  Festival Hydro, an Ontario utility, to within 3 cents
  (leaving out transmission charges for the largest type, as its sample does). This project isn't affiliated with or endorsed by Festival Hydro.

## Where it stands

Loading files, checking and estimating, staff review, customer accounts and billing all work, with a web interface for staff.
It can't yet send data to Ontario's central meter data system, which is run by the IESO, the province's grid operator. Nothing
here has been certified for real billing.

It's built with Python, React, ClickHouse (a database made for huge volumes of data, used for the readings) and Postgres
(for accounts and bills).

The rest of this page is for people who want to run it or look under the hood.

## Glossary

| Term | What it means |
|---|---|
| **MDM** | Meter data management: collecting, checking and storing meter readings so they can be billed |
| **VEE** | Validation, estimation and editing: checking readings, filling gaps, and letting a person fix what's left |
| **IESO** | Independent Electricity System Operator. It runs Ontario's power grid and the central system that smart meter data goes to |
| **OEB** | Ontario Energy Board. It regulates utilities and approves the rates they charge |
| **Interval** | One slice of time a meter measures, such as an hour or 15 minutes |
| **Register** | The meter's running total, like a car's odometer. The intervals should add up to how much it moved |
| **kWh and kW** | kWh is how much electricity was used. kW is how fast it was being used at one moment |
| **Demand** | A customer's highest kW in a billing period. Larger businesses pay for it, because the grid has to be big enough for their peak |
| **Rate class** | The type of customer, such as residential or small business. It decides which delivery rates apply |
| **Time-of-use** | A price plan where electricity costs more at busy times of day |
| **Ultra-low overnight** | A price plan with very cheap power overnight and a higher price at suppertime on weekdays |
| **Tiered** | A price plan with one price up to a monthly limit, and a higher price after that |
| **Market price** | What larger businesses pay: a price that changes every hour |
| **Net metering** | Customers with solar panels get credit for the power they send back to the grid |
| **Class A** | Very large customers whose share of certain system costs depends on their use at the grid's busiest hours |
| **Retailer contract** | A deal to buy electricity from a separate company, not at the regulated price |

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

### Sign in with Google (optional)

1. In the [Google Cloud console](https://console.cloud.google.com/auth/clients), create a project and an OAuth client of type "Web application".
2. Add `http://localhost:8000/api/google/return` as an authorized redirect URI. If you use another address, set `MDM_URL` to it and
   change the URI to match.
3. Put the client ID and secret in `.env` as `GOOGLE_CLIENT_ID` and `GOOGLE_CLIENT_SECRET`. Never commit them.
4. Give each person access: `.venv/bin/python -m openmdm user THEIR_NAME --google THEIR_EMAIL`. Anyone else is turned away.

If you installed an earlier version, run `.venv/bin/python -m openmdm init` first to update the database.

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
