"""
Central configuration. Edit this file to change thresholds, ports, and email settings.
"""

# --- Sensor ---
SERIAL_PORT = "/dev/ttyAMA0"
SERIAL_BAUDRATE = 9600
POLL_INTERVAL_SECONDS = 60

# --- Database ---
DB_PATH = "air_quality.db"
RETENTION_DAYS = 62          # readings older than this are deleted automatically

# --- Alert thresholds (ug/m3, atmospheric concentrations) ---
# Based on WHO 2021 Air Quality Guidelines (annual averages).
# PM1.0 has no official WHO limit; 5 ug/m3 is used as an ultrafine-hazard threshold.
THRESHOLDS = {
    "pm1_0_atm": 1.0,
    "pm2_5_atm": 5.0,
    "pm10_atm": 15.0,
}

# Minimum time between alert messages for the same metric (seconds).
# Prevents message flooding when a sensor is stuck above threshold.
ALERT_COOLDOWN_SECONDS = 3600   # 1 hour

# --- Telegram ---
# Bot token via environment variable:
#   export TELEGRAM_BOT_TOKEN="123456:ABC-your-token"
#
# Add all recipient chat IDs to the list below.
# You can also set a single ID via env var TELEGRAM_CHAT_ID (for backwards compat).
#
# How to find a chat ID:
#   1. Message @BotFather on Telegram -> /newbot -> copy the token
#   2. Message your new bot, then open:
#      https://api.telegram.org/bot<TOKEN>/getUpdates
#      and copy the "id" field from the "chat" object
TELEGRAM_CHAT_IDS = [
     "282730509",
     "479506574",
]

# --- SCD30 Sensor (CO2, Temperature, Humidity) ---
SCD30_I2C_BUS = 1  # I2C bus number on Raspberry Pi (1 on all modern Pi models)

# Thresholds based on ASHRAE 62.1, ASHRAE Standard 55, and WHO Housing Guidelines (2018).
SCD30_THRESHOLDS = {
    "co2":         {"max": 1000.0},              # ppm  - ASHRAE 62.1 acceptable indoor limit
    "temperature": {"min": 18.0, "max": 26.0},   # C    - WHO min 18C, ASHRAE 55 max 26C
    "humidity":    {"min": 30.0, "max": 65.0},   # %RH  - ASHRAE 55 comfort zone
}