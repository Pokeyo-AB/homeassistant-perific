# Energy statistics backfill — design

## Intent
The Energy dashboard should show the meter's real consumption for the past, not
only from the day the Energy Total sensor was added. The Perific cloud already
stores the meter's kWh counter (`hwi`) per hour; the integration should copy it
into Home Assistant's long-term statistics and keep it current, without the user
fetching tokens or running scripts.

## Approaches
- **A. Separate external statistic (chosen).** The integration owns
  `perific:energy_import_<item_id>` (and `..._export_..`), backfills it on first
  start and tops it up hourly. Gaps from HA or Perific outages refill on the next
  run. Same pattern as HA's Opower and Tibber integrations. Cost: the dashboard
  lags about an hour.
- B. Import into the Energy Total sensor's own statistics. Live, but must stay
  aligned with sums HA compiles itself; restarts and outages leave gaps or jumps
  that need manual repair. Rejected for that reason.

## Goals
- Hourly import/export energy history from the device's first data to now.
- Self-healing: each run continues from the last imported hour.
- Works unattended with the credentials the integration already has.

## Non-goals
- Cost statistics (can follow later from Nord Pool history).
- Devices without `hwi`/`hwo` (older firmware, packet v2): skipped, nothing created.
- Changing the existing sensors.

## Anti-goals
- Never write a sum that goes backwards or jumps: a wrong history is worse than none.
- Never hammer the Perific API (bounded chunks, one run at a time).

## Design
- New module `statistics.py`, called once after setup and then every hour.
- Data: `PUT /getphasedata` with `Resolution: Hour`, `GroupBy: Day`, fetched in
  7-day chunks. Each hourly row's `hwi` is the counter at the **end** of that hour
  (checked: `hwi(01:00) − hwi(00:00)` equals the 01:00 row's `hwpi` sum).
- Statistic row for hour *t*: `start = t`, `state = hwi(t)`,
  `sum = previous sum + (hwi(t) − hwi(t−1))`. A decrease is treated as a counter
  reset and adds `hwi(t)`. Missing hours are skipped; the next delta covers them.
- Start point: the last row of the statistic (`get_last_statistics`); if none,
  the device's `CreationTime`.
- Metadata: `source: perific`, `unit: kWh`, `has_sum: true`, `has_mean: false`,
  name `Perific <device> energy import` / `... export`.
- Export statistic only when the device reports `hwo`.
- Only the last complete hour is imported (never the running hour).

## Left to the builder
Exact chunk size if the API limits it, retry/backoff details, logging levels.

## Rollout
Release v1.2.0 through the Marketplace; then point the Energy dashboard's grid
source at `perific:energy_import_1743090273405`, and check October against the
invoice (1,073 kWh).
