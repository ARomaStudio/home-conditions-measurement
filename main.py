"""
Home Conditions Measurement - PMS5003 + SCD30 poller.

Reads both sensors every POLL_INTERVAL_SECONDS, stores readings in
SQLite, sends Telegram alerts when thresholds are exceeded, and sends
charts at 08:00 and 20:00 local time.

PMS5003 wiring (sensor -> Raspberry Pi GPIO header):
  VCC   -> Pin 2  (5 V)
  GND   -> Pin 6  (GND)
  TX    -> Pin 10 (GPIO 15 / UART RX)
  RX    -> Pin 8  (GPIO 14 / UART TX)

SCD30 wiring (sensor -> Raspberry Pi GPIO header):
  VCC -> Pin 1  (3.3V)
  GND -> Pin 6  (GND)
  SDA -> Pin 3  (GPIO2)
  SCL -> Pin 5  (GPIO3)

Set Telegram credentials before running:
  export TELEGRAM_BOT_TOKEN="123456:ABC..."
  export TELEGRAM_CHAT_ID="123456789"
"""

# Python 2.7: inject lru_cache into functools so matplotlib can find it
import functools
if not hasattr(functools, 'lru_cache'):
    from functools32 import lru_cache
    functools.lru_cache = lru_cache

import logging
import time
from datetime import datetime

import alerts
import config
import database
import reports
from pms5003 import PMS5003, PMS5003Error
from scd30 import SCD30, SCD30Error

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

PURGE_EVERY_N_READINGS = 60   # DB cleanup once per hour (60 x 1 min)


def _init_scd30():
    """Try to initialise the SCD30. Returns the sensor or None if unavailable."""
    try:
        sensor = SCD30(bus_num=config.SCD30_I2C_BUS)
        logger.info("SCD30 initialised on I2C bus %d", config.SCD30_I2C_BUS)
        return sensor
    except Exception as exc:
        logger.warning("SCD30 not available: %s", exc)
        return None


def main():
    logger.info("Initialising database at '%s'", config.DB_PATH)
    database.init_db()

    logger.info(
        "Opening serial port %s at %d baud", config.SERIAL_PORT, config.SERIAL_BAUDRATE
    )
    logger.info(
        "Poll interval: %ds  |  Retention: %d days  |  Reports at: %s",
        config.POLL_INTERVAL_SECONDS,
        config.RETENTION_DAYS,
        ", ".join("%02d:00" % h for h in reports.REPORT_HOURS),
    )

    reading_count = 0
    report_sent = {}
    scd30 = _init_scd30()

    with PMS5003(port=config.SERIAL_PORT, baudrate=config.SERIAL_BAUDRATE) as sensor:
        while True:
            loop_start = time.time()
            now = datetime.now()   # local time - used for report scheduling

            # --- PMS5003 reading ---
            try:
                data = sensor.read()
                reading_count += 1

                database.save(data)
                logger.info(
                    "[#%d] PM1.0=%d  PM2.5=%d  PM10=%d ug/m3 (atm)",
                    reading_count, data.pm1_0_atm, data.pm2_5_atm, data.pm10_atm,
                )
                alerts.check_and_alert(data)

                if reading_count % PURGE_EVERY_N_READINGS == 0:
                    deleted = database.purge_old_records()
                    if deleted:
                        logger.info("Purged %d old record(s) from database", deleted)

            except PMS5003Error as exc:
                logger.warning("PMS5003 read error: %s", exc)

            # --- SCD30 reading ---
            if scd30 is not None:
                try:
                    env = scd30.read()
                    database.save_environment(env)
                    logger.info(
                        "CO2=%.1f ppm  Temp=%.1f C  Humidity=%.1f %%RH",
                        env.co2, env.temperature, env.humidity,
                    )
                    alerts.check_and_alert_scd30(env)
                except SCD30Error as exc:
                    logger.warning("SCD30 read error: %s", exc)

            # --- Scheduled reports (08:00 and 20:00) ---
            if reports.is_report_due(report_sent, now):
                logger.info("Generating scheduled report for %02d:00 ...", now.hour)
                try:
                    reports.generate_and_send(now)
                    report_sent[now.hour] = now.date().isoformat()
                except Exception as exc:
                    logger.error("Report generation failed: %s", exc)

            elapsed = time.time() - loop_start
            sleep_time = config.POLL_INTERVAL_SECONDS - elapsed
            if sleep_time > 0:
                time.sleep(sleep_time)


if __name__ == "__main__":
    main()