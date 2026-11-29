"""Constants for the Perific Meter integration."""

DOMAIN = "perific"
API_URL = "https://api.enegic.com"

ATTR_VOLTAGE_L1 = "voltage_l1"
ATTR_VOLTAGE_L2 = "voltage_l2"
ATTR_VOLTAGE_L3 = "voltage_l3"

ATTR_CURRENT_L1 = "current_l1"
ATTR_CURRENT_L2 = "current_l2"
ATTR_CURRENT_L3 = "current_l3"

ATTR_MINUTE_CURRENT_L1 = "minute_current_l1"
ATTR_MINUTE_CURRENT_L2 = "minute_current_l2"
ATTR_MINUTE_CURRENT_L3 = "minute_current_l3"

ATTR_POWER_L1 = "power_l1"
ATTR_POWER_L2 = "power_l2"
ATTR_POWER_L3 = "power_l3"
ATTR_POWER_TOTAL = "power_total"

ATTR_ENERGY_TOTAL = "energy_total"
ATTR_ENERGY_EXPORT_TOTAL = "energy_export_total"

ATTR_ID="ItemId"
ATTR_NAME = "Name"
ATTR_SYSTEM_NAME="SystemName"
ATTR_ITEM_CATEGORY="ItemCategory"
ATTR_ITEM_TYPE="ItemType"
ATTR_ITEM_SUB_TYPE="ItemSubType"
ATTR_MAC_ADDRESS="MacAddress"
ATTR_TIME_ZONE="TimeZone"
ATTR_CREATION_TIME="CreationTime"

ATTR_WIFI_SIGNAL = "wifi_signal"
ATTR_FIRMWARE = "firmware"

# ItemSubType values of first-generation ("EM1") Phase devices, which report
# current (iavg) and optionally an optical sensor, but no meter counter.
LEGACY_SUB_TYPES = {"CurrentSensor", "OpticalSensor", "None", "EM1", "EM1One"}
