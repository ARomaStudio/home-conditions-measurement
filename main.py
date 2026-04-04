"""
Home Conditions Measurement - PMS5003 poller.

Reads the sensor every POLL_INTERVAL_SECONDS, stores every reading in
SQLite, purges records older than RETENTION_DAYS, sends Telegram alerts
when thresholds are exceeded, and sends three 12-hour charts at 08:00
and 20:00 local time.

Wiring (sensor -> Raspberry Pi GPIO header):
  VCC   -> Pin 2  (5 V)
  GND   -> Pin 6  (GND)
  TX    -> Pin 10 (GPIO 15 / UART RX)
  RX    -> Pin 8  (GPIO 14 / UART TX)  [optional - not needed for read-only]
  SET   -> Pin 2  (5 V)                [continuous mode]
  RESET -> Pin 2  (5 V)

Enable UART on Raspberry Pi OS:
  sudo raspi-config -> Interface Options -> Serial Port
    login shell over serial -> No
    serial port hardware enabled -> Yes
  Then reboot.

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

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

PURGE_EVERY_N_READINGS = 60   # DB cleanup once per hour (60 x 1 min)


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

    with PMS5003(port=config.SERIAL_PORT, baudrate=config.SERIAL_BAUDRATE) as sensor:
        while True:
            loop_start = time.time()
            now = datetime.now()   # local time - used for report scheduling

            # --- Sensor reading ---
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
                logger.warning("Sensor read error: %s", exc)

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