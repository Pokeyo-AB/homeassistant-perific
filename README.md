# Perific for Home Assistant

An unofficial Home Assistant integration for [Perific](https://perific.com) energy
meters. It reads your meter through the Perific cloud and gives you live current,
voltage and power per phase, the meter's own energy counter, and hourly energy
history (total and per phase) for the Energy dashboard.

> Not made or endorsed by Perific Technologies AB. The Perific name and logo (used
> as the integration icon) are their trademarks.

## Supported devices

| Device | Status |
|---|---|
| **Perific One** (`EM2One`, reads the meter's HAN port) | Supported: all sensors and energy statistics |
| **Perific Max** (`EM2Max`) | Expected to work like the One; not verified |
| First-generation devices (current / optical sensor, shown as "Perific (older model)") | Current per phase; energy history estimated from current × voltage like the Perific app (or real energy from an optical sensor). New in 1.5.0, feedback welcome |
| Perific Flow, Hub and other products | Not yet: see [#14](https://github.com/Pokeyo-AB/homeassistant-perific/issues/14) |

You need a Perific account (the one you use in the Perific app) and Home Assistant
2025.4 or newer. The integration icon needs Home Assistant 2026.3 or newer.

## Installation

[![Open your Home Assistant instance and open this repository in the Marketplace.](https://my.home-assistant.io/badges/marketplace_repository.svg)](https://my.home-assistant.io/redirect/marketplace_repository/?owner=Pokeyo-AB&repository=homeassistant-perific&category=integration)
[![Open your Home Assistant instance and start setting up Perific.](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=perific)

### Marketplace / HACS (recommended)

1. On Home Assistant 2026.11+: **Settings → Marketplace → Add from link**, and add
   `https://github.com/Pokeyo-AB/homeassistant-perific`.
   With HACS: **HACS → ⋮ → Custom repositories**, the same URL, category *Integration*.
2. Install **Perific** and restart Home Assistant.
3. **Settings → Devices & services → Add integration → Perific**, and sign in
   with your Perific account:
   - **Username**: the e-mail address you sign in to the Perific app with.
   - **Password**: your Perific account password.

   One entry covers every device on the account. To add another Perific account,
   add the integration again.

Updates then show up in the Marketplace / HACS like any other integration.

<details>
<summary>Manual installation</summary>

Copy the contents of this repository into `/config/custom_components/perific/` and
restart Home Assistant. You update by replacing the folder.

</details>

> **Upgrading from an old `git clone` install?** Delete
> `/config/custom_components/homeassistant-perific` before installing through the
> Marketplace / HACS. Both copies register the `perific` domain and conflict. Your
> configuration is kept.

## What you get

Each Perific meter becomes a device with these entities:

| Entity | Notes |
|---|---|
| Current L1–L3 | Real-time, every 10 seconds |
| Minute current L1–L3 | Average over the last minute; steadier for estimating consumption on devices without an energy counter. Disabled by default on devices that report one |
| Voltage L1–L3 | |
| Power L1–L3, Power total | Voltage × current (apparent power). Reads higher than real consumption for motors and electronics; use the energy figures below for consumption |
| Energy Total | The meter's own import counter (kWh). Exact, and the right source for the Energy dashboard |
| Energy Export Total | Exported energy (solar), if the device reports it |
| Wi-Fi signal, Firmware, Meter online | Diagnostics. *Meter online* turns off when Perific has had no data from the meter for 3 minutes |
| MAC address, Item ID, Model, Time zone, … | Diagnostics, disabled by default |

The device page shows the model (e.g. *Perific One*), the firmware and the serial
number.

## How data is updated

- **Live values** (current, voltage, power, energy counter, Wi-Fi, online) are
  polled from the Perific cloud every 10 seconds. If the cloud does not answer,
  the last values are kept for up to 3 minutes before the entities become
  unavailable.
- **Energy history** is fetched from the Perific cloud at 10 minutes past every
  hour, once Perific has closed the previous hour (see [Energy history](#energy-history)).
- **The device list** is checked every hour (see [Devices added or removed](#devices-added-or-removed)).

All requests go through one rate limiter, at most four per second.

## Known limitations

- **Cloud only.** The devices have no local API: they send encrypted data to
  Perific's servers only, so the integration needs the Perific cloud and an
  internet connection. For local meter data, use a P1/HAN reader on the
  electricity meter.
- **10-second resolution.** Live values update every 10 seconds, not faster.
- **First-generation devices without a meter counter** estimate energy from
  current × voltage, which reads high; calibrate them against your meter
  (see [Calibrating first-generation devices](#calibrating-first-generation-devices)).
- **History depends on Perific.** The energy history is as complete as what the
  Perific cloud returns; hours it does not have are skipped.
- **Read-only.** The integration does not change device settings (load balancing
  limits, phases); use the Perific app for that.
- **Unofficial.** It uses the same API as the Perific web app, which is not
  documented and could change.

## Energy dashboard

**Recommended setup:** use **Energy Total** as the grid consumption source in
**Settings → Dashboards → Energy**, with a price sensor (for example from Nord Pool,
plus your grid fees and taxes). Home Assistant then calculates the cost per hour
by itself.

### Energy history

The integration also copies the meter's hourly history from the Perific cloud
into long-term statistics, back to the day the device was set up:

| Statistic | ID |
|---|---|
| Perific *device* energy import | `perific:energy_import_<item id>` |
| Perific *device* energy export | `perific:energy_export_<item id>` (when reported) |
| Perific *device* energy import L1 / L2 / L3 | `perific:energy_import_l1_<item id>`, … |

- The first start backfills the history, which takes a few minutes. After that,
  every completed hour is added at ten past the hour, and hours missed while Home
  Assistant or the Perific cloud was down are filled in. The newest hour therefore
  shows up about an hour late.
- Show them in a **Statistics graph** card, for example energy per phase per day
  to see which phase carries the load.
- On first-generation devices the history is worked out the way the Perific app
  does it: the hourly average current × voltage (measured, else the voltage set in
  the Perific app, else 230 V), or the optical sensor's energy counter when there
  is one. L4 counts as production (export) only when the Perific settings define
  a production channel. Hours above 50 kWh are treated as bad data and skipped.
  Current × voltage ignores the power factor, so it reads high, especially at low
  load: calibrate it (below) before using it for costs.
- You can also pick *energy import* as the Energy dashboard's grid source to see the
  full history there. Home Assistant then cannot calculate cost from a price sensor
  (imported statistics need a cost statistic), so you get kWh without cost.

### Calibrating first-generation devices

Compare the *energy import* statistic with your real meter (your grid operator's
hourly or daily values) over a few weeks, then open **Settings → Devices &
services → Perific → Configure** and set, per device:

calibrated kWh per hour = **scale** × estimate − **offset**

For example, one user's fit was scale 1.077 and offset 0.677 kWh per hour, which
landed within 1 % of the meter. The phases L1–L3 are scaled in proportion. Devices
with an optical sensor measure the meter's real energy and are not offered
calibration.

Each calibration applies **from a date** (*Apply from*, default today):

- **Today**: new hours use the new values; history stays as it is.
- **A past date**: the history is recalculated from that date; earlier hours keep
  their values. Nothing is deleted.
- **On or before the device's first day** (shown in the form): all history is
  recalculated. This is what a first calibration usually wants.

A calibration with the same date replaces it, and **Configure → Remove
calibrations** removes one (its hours are recalculated with the one before).
A calibration saved before 1.7 counts as one from the beginning; upgrading does
not recalculate anything.

Keep in mind:
- The fit can drift over months (one user saw the same calibration read 5–7 % low
  on year-old history while matching the last months within 1 %). Re-fit it now
  and then against recent meter data and save it from today, or from the start
  of the period you fitted, so older periods keep their own fit.
- With an offset, hours whose estimate is below offset ÷ scale import as 0 kWh,
  so a small night-time base load can disappear; check the fit against your
  meter at low load too.
- Since 1.6.0 a device without a production channel has no *energy export*
  statistic any more (1.5.x could import bogus export there). If you added it to
  the Energy dashboard, remove it there.

## Use cases

- **Replace a P1 reader**: on a Perific One the *Energy Total* sensor is the
  meter's own counter, so it can be the Energy dashboard's grid source with no
  extra dongle or splitter on the HAN port.
- **Find the busy phase**: the per-phase energy statistics show which phase
  carries the load over days and months, which helps when moving a heater or
  charger to another phase.
- **Warn before the main fuse trips**: the per-phase current sensors update every
  10 seconds; see the automation below.
- **Solar on L4** (first-generation devices with a production channel): export
  history from L4.

## Examples

**Notify when a phase stays above 18 A for five minutes** (adjust the entity IDs
and the threshold to your fuse):

```yaml
alias: High load on a phase
triggers:
  - trigger: numeric_state
    entity_id:
      - sensor.lastbalancer_current_l1
      - sensor.lastbalancer_current_l2
      - sensor.lastbalancer_current_l3
    above: 18
    for: "00:05:00"
actions:
  - action: notify.notify
    data:
      message: "{{ trigger.to_state.name }} is at {{ trigger.to_state.state }} A"
mode: single
```

**Energy per phase per day** as a Statistics graph card (use your device's item
ID, shown on the device page as the serial number):

```yaml
type: statistics-graph
title: Energy per phase
entities:
  - entity: perific:energy_import_l1_<item id>
    name: L1
  - entity: perific:energy_import_l2_<item id>
    name: L2
  - entity: perific:energy_import_l3_<item id>
    name: L3
stat_types:
  - change
chart_type: bar
period: day
days_to_show: 30
```

## Devices added or removed

The integration checks your Perific account's device list every hour. A new
device gets its sensors without a restart. A device that has been gone from the
account for a day is removed from Home Assistant together with its entities; a
device that only drops out briefly is kept. You can also delete a device by hand
once it is no longer on the account. The last device on an account is never
removed automatically.

## Removal

1. **Settings → Devices & services → Perific → ⋮ → Delete**.
2. Uninstall **Perific** in the Marketplace / HACS (or delete
   `/config/custom_components/perific`) and restart Home Assistant.

The imported energy statistics stay in Home Assistant until you delete them under
**Developer tools → Statistics**.

## Troubleshooting

- **Everything is unavailable:** the Perific cloud has been unreachable for more
  than 3 minutes, or the sign-in failed. Shorter outages keep the last values.
  Check **Settings → System → Logs** for `perific`.
- **Meter online is off:** Perific is reachable, but has no fresh data from the
  meter. Check the meter's Wi-Fi (see *Wi-Fi signal*) and power.
- **Energy Total is unknown:** your device does not report an energy counter
  (older firmware). Current and voltage still work.

## Development

The repository root is the integration package. Tests:

```bash
python -m venv venv && . venv/bin/activate
pip install -r requirements_test.txt
cd tests && python -m pytest -q
```

GitHub Actions runs them on every push and pull request. Issues and pull requests
are welcome; for a new device type, a sample `getlatestpackets` response (from the
Perific web app's network tab, with IDs blurred) helps a lot.

## License

[Apache License 2.0](LICENSE)
