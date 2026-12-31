# To do

Roughly in order. Smaller limits and the billing assumptions a utility needs to confirm are in the [README](README.md).

## Next

- [ ] Start billing runs from the web page, with a preview to approve before any bill is final
- [ ] Roles: who can review reads, change accounts and approve bills
- [ ] Second approval for large edits, and limits on sign-in attempts
- [ ] Link to the source code from the web interface, which the AGPL expects of hosted versions

## Billing

- [ ] Enforce the rate class rules: written notice one billing cycle ahead, and normally one change a year
- [ ] Bills to send to customers (PDF or an export), and an export for accounting systems
- [ ] Demand in kVA, and the 90% kVA rule
- [ ] Retailer contracts, Class A customers, EV charging station rates and single-register net meters
- [ ] Real market prices and global adjustment. The sample prices are invented
- [ ] Check the Standard Supply Service Code rules against the current version. The one used is from January 2023
- [ ] Rates after 2027, and electricity prices after October 31, 2027

## Reads and VEE

- [ ] Scale estimates to the register when a meter is silent for several days in a row
- [ ] Check the Ontario profile against the current IESO standard. The one used is from 2008
- [ ] Meter changes, transformer multipliers and meter flags such as outage or test mode
- [ ] Linear interpolation and class load profiles
- [ ] Adapters for real meter file formats
- [ ] Exchange data with the IESO's provincial meter data system (MDM/R)

## Running it

- [ ] Load test at 100 million reads a day
- [ ] Test on real, anonymized meter data. Everything so far is synthetic
- [ ] Run loading, VEE and billing on a schedule, with alerts when something fails
- [ ] Backups, and a tested way to restore them
- [ ] Automated tests on every push
