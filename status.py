"""
On-demand status report.

Reads one measurement from the sensor, sends current values to Telegram,
then generates and sends PM1.0 / PM2.5 / PM10 charts for the last 8 hours.

Usage:
  python status.py
"""

# Python 2.7: inject lru_cache into functools so matplotlib can find it
import functools
if not hasattr(functools, 'lru_cache'):
    from functools32 import lru_cache
    functools.lru_cache = lru_cache

import io
import json
import logging
import os
import sqlite3
import sys
import uuid
import urllib2
from datetime import datetime, timedelta

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

import config
from pms5003 import PMS5003, PMS5003Error

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s  %(levelname)-8s  %(message)s",
    datefmt="%Y-%m-%d %H:%M:%S",
)
logger = logging.getLogger(__name__)

CHART_HOURS = 8


# ---------------------------------------------------------------------------
# Telegram helpers
# ---------------------------------------------------------------------------

def _get_token():
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    if not token:
        logger.error("TELEGRAM_BOT_TOKEN not set.")
        sys.exit(1)
    return token


def _get_chat_ids():
    ids = list(config.TELEGRAM_CHAT_IDS)
    env_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env_id and env_id not in ids:
        ids.append(env_id)
    if not ids:
        logger.error("No chat IDs configured. Set TELEGRAM_CHAT_ID or add to config.TELEGRAM_CHAT_IDS.")
        sys.exit(1)
    return ids


def _send_message(text):
    token = _get_token()
    url = "https://api.telegram.org/bot%s/sendMessage" % token
    for chat_id in _get_chat_ids():
        payload = json.dumps({
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
        })
        req = urllib2.Request(url, data=payload, headers={"Content-Type": "application/json"})
        try:
            resp = urllib2.urlopen(req, timeout=10)
            resp.close()
            logger.info("Message sent to chat %s.", chat_id)
        except urllib2.URLError as exc:
            logger.error("Failed to send message to chat %s: %s", chat_id, exc)


def _send_photo(image_buf, caption):
    token = _get_token()
    image_data = image_buf.read()
    url = "https://api.telegram.org/bot%s/sendPhoto" % token

    for chat_id in _get_chat_ids():
        boundary = uuid.uuid4().hex
        b = boundary.encode()
        body = (
            b"--" + b + b"\r\n"
            b'Content-Disposition: form-data; name="chat_id"\r\n\r\n'
            + chat_id.encode() + b"\r\n"
            + b"--" + b + b"\r\n"
            b'Content-Disposition: form-data; name="caption"\r\n\r\n'
            + caption.encode() + b"\r\n"
            + b"--" + b + b"\r\n"
            b'Content-Disposition: form-data; name="photo"; filename="chart.png"\r\n'
            b"Content-Type: image/png\r\n\r\n"
            + image_data + b"\r\n"
            + b"--" + b + b"--\r\n"
        )

        req = urllib2.Request(
            url, data=body,
            headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary},
        )
        try:
            resp = urllib2.urlopen(req, timeout=30)
            resp.close()
            logger.info("Chart sent to chat %s: %s", chat_id, caption)
        except urllib2.URLError as exc:
            logger.error("Failed to send chart to chat %s: %s", chat_id, exc)


# ---------------------------------------------------------------------------
# Current reading
# ---------------------------------------------------------------------------

def read_current():
    logger.info("Reading sensor on %s ...", config.SERIAL_PORT)
    with PMS5003(port=config.SERIAL_PORT, baudrate=config.SERIAL_BAUDRATE) as sensor:
        # Discard first frame - sensor needs a moment to stabilise
        try:
            sensor.read()
        except PMS5003Error:
            pass
        data = sensor.read()
    return data


def send_current(data):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    text = (
        "<b>Air Quality - Current Reading</b>\n"
        "%s\n"
        "\n"
        "<b>Atmospheric concentrations:</b>\n"
        "  PM1.0 : %d ug/m3\n"
        "  PM2.5 : %d ug/m3\n"
        "  PM10  : %d ug/m3\n"
        "\n"
        "<b>Standard (CF=1):</b>\n"
        "  PM1.0 : %d ug/m3\n"
        "  PM2.5 : %d ug/m3\n"
        "  PM10  : %d ug/m3"
    ) % (
        now,
        data.pm1_0_atm, data.pm2_5_atm, data.pm10_atm,
        data.pm1_0_std, data.pm2_5_std, data.pm10_std,
    )
    _send_message(text)


# ---------------------------------------------------------------------------
# Historical charts
# ---------------------------------------------------------------------------

def fetch_history():
    cutoff = (
        datetime.utcnow() - timedelta(hours=CHART_HOURS)
    ).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"

    if not os.path.exists(config.DB_PATH):
        logger.warning("Database not found at '%s' - skipping charts.", config.DB_PATH)
        return [], [], [], []

    with sqlite3.connect(config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            """
            SELECT timestamp, pm1_0_atm, pm2_5_atm, pm10_atm
              FROM measurements
             WHERE timestamp >= ?
             ORDER BY timestamp
            """,
            (cutoff,),
        ).fetchall()

    if not rows:
        logger.warning("No data in the last %d hours - skipping charts.", CHART_HOURS)
        return [], [], [], []

    timestamps, pm1_0, pm2_5, pm10 = [], [], [], []
    for row in rows:
        timestamps.append(datetime.strptime(row["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
        pm1_0.append(row["pm1_0_atm"])
        pm2_5.append(row["pm2_5_atm"])
        pm10.append(row["pm10_atm"])
    return timestamps, pm1_0, pm2_5, pm10


def make_chart(title, timestamps, values, threshold, color):
    fig, ax = plt.subplots(figsize=(11, 4.5))

    ax.plot(timestamps, values, color=color, linewidth=1.8,
            marker="o", markersize=2.5, label="Measured (atmospheric)")
    ax.fill_between(
        timestamps, values, threshold,
        where=[v > threshold for v in values],
        color="red", alpha=0.15, label="_nolegend_",
    )
    ax.axhline(
        threshold, color="red", linewidth=1.2,
        linestyle="--", label="WHO limit (%s ug/m3)" % threshold,
    )
    ax.set_title(title, fontsize=13, fontweight="bold", pad=10)
    ax.set_xlabel("Time", fontsize=10)
    ax.set_ylabel("ug/m3", fontsize=10)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig.autofmt_xdate(rotation=45)
    y_max = max(values) if values else 0
    y_max = max(y_max, threshold) * 1.25 + 2
    ax.set_ylim(bottom=0, top=y_max)
    ax.grid(axis="y", linestyle=":", linewidth=0.7, alpha=0.7)
    ax.legend(fontsize=9)
    fig.tight_layout()

    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return buf


def send_charts(timestamps, pm1_0, pm2_5, pm10):
    now = datetime.now()
    period = "%s-%s" % (
        (now - timedelta(hours=CHART_HOURS)).strftime("%H:%M"),
        now.strftime("%H:%M"),
    )
    charts = [
        ("PM1.0", "Ultrafine particles (PM1.0)", pm1_0, config.THRESHOLDS["pm1_0_atm"], "#4C72B0"),
        ("PM2.5", "Fine particles (PM2.5)",       pm2_5, config.THRESHOLDS["pm2_5_atm"], "#DD8452"),
        ("PM10",  "Coarse particles (PM10)",       pm10,  config.THRESHOLDS["pm10_atm"],  "#C44E52"),
    ]
    for short_name, full_name, values, threshold, color in charts:
        buf = make_chart(full_name, timestamps, values, threshold, color)
        caption = "%s - last %dh (%s)" % (full_name, CHART_HOURS, period)
        _send_photo(buf, caption)


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # 1. Current reading
    try:
        data = read_current()
        logger.info("PM1.0=%d PM2.5=%d PM10=%d ug/m3 (atm)",
                    data.pm1_0_atm, data.pm2_5_atm, data.pm10_atm)
        send_current(data)
    except PMS5003Error as exc:
        logger.error("Sensor error: %s", exc)
        sys.exit(1)

    # 2. Historical charts
    timestamps, pm1_0, pm2_5, pm10 = fetch_history()
    if timestamps:
        send_charts(timestamps, pm1_0, pm2_5, pm10)