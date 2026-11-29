# Home Assistant Perific Custom Integration

An unofficial Home Assistant integration for Perific energy meters. It is not
made or endorsed by Perific Technologies AB; the Perific name and logo (used as
the integration icon) are their trademarks.

## Installation Instructions

### HACS / Marketplace (recommended)

Add `https://github.com/Pokeyo-AB/homeassistant-perific` as a custom repository
(category: Integration) in HACS, or in Settings → Marketplace → Add from link on
Home Assistant 2026.11+. Install **Perific Meter** and restart Home Assistant.

If you installed it earlier with `git clone`, delete
`/config/custom_components/homeassistant-perific` first: both copies register the
`perific` domain and conflict.

### Manual install

### 1. Download the Integration

Open a terminal on your Home Assistant server and run:

```sh
cd /config/custom_components
git clone https://github.com/Pokeyo-AB/homeassistant-perific.git homeassistant-perific
```

### 2. Restart Home Assistant

- Go to **Settings > System > Restart** in Home Assistant, or run:
  ```sh
  ha core restart
  ```

### 3. Configure the Integration

- After restart, go to **Settings > Devices & Services > Integrations**.
- Click "Add Integration" and search for "Perific" (or the integration name).
- Follow the setup instructions.

---

## Energy dashboard

The integration copies the meter's own kWh counter into Home Assistant's
long-term statistics, hour by hour:

- `Perific <device> energy import` (`perific:energy_import_<item id>`)
- `Perific <device> energy export` (`perific:energy_export_<item id>`), when the device reports export
- `Perific <device> energy import L1` / `L2` / `L3` (`perific:energy_import_l1_<item id>`, …): energy per phase, for statistics graphs (e.g. to see which phase carries the load)

Use these as the grid consumption (and return) sources in **Settings → Dashboards →
Energy**. On first start the integration backfills history from the device's
first data, which can take a few minutes; after that it adds each completed hour,
and fills in any hours it missed while Home Assistant or the Perific cloud was down. Statistics added in a later
version are backfilled once on their first run.
The newest hour shows up about an hour late. For live values use the **Energy
Total** sensor.

The **Power** sensors are voltage × current (apparent power) and read higher than
the real consumption for motors and electronics; use the energy statistics for
consumption and cost.

---

## Sample Configuration

Add the following to your `configuration.yaml`:

```yaml
utility_meter:
  monthly_energy:
    source: sensor.energiforbrukning
    cycle: monthly
  daily_energy:
    source: sensor.energiforbrukning
    cycle: daily

sensor:
  - platform: integration
    name: "Energiförbrukning"
    unique_id: house_energy_total
    source: sensor.lastbalancer_perific_lastbalancer_power_total
    method: left
    round: 3
```

- Adjust the sensor names as needed to match your setup.
- Restart Home Assistant after updating your configuration.

---

**Note:**

- Keep your token secure and do not share it.
- You can remove the token from your GitHub account after installation if you wish.
