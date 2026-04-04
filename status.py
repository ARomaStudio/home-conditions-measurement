"""
On-demand status report.

Reads both sensors, sends current values to Telegram,
then sends PM and environment charts for the last 8 hours.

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
from scd30 import SCD30, SCD30Error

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
# Sensor reading
# ---------------------------------------------------------------------------

def read_pms5003():
    logger.info("Reading PMS5003 on %s ...", config.SERIAL_PORT)
    with PMS5003(port=config.SERIAL_PORT, baudrate=config.SERIAL_BAUDRATE) as sensor:
        try:
            sensor.read()  # discard first frame - sensor stabilisation
        except PMS5003Error:
            pass
        return sensor.read()


def read_scd30():
    logger.info("Reading SCD30 on I2C bus %d ...", config.SCD30_I2C_BUS)
    with SCD30(bus_num=config.SCD30_I2C_BUS) as sensor:
        return sensor.read()


def send_current(pm_data, env_data):
    now = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

    pm_section = (
        "<b>Air Quality (PMS5003)</b>\n"
        "  PM1.0 : %d ug/m3\n"
        "  PM2.5 : %d ug/m3\n"
        "  PM10  : %d ug/m3"
    ) % (pm_data.pm1_0_atm, pm_data.pm2_5_atm, pm_data.pm10_atm)

    if env_data is not None:
        env_section = (
            "\n\n"
            "<b>Environment (SCD30)</b>\n"
            "  CO2         : %.1f ppm\n"
            "  Temperature : %.1f C\n"
            "  Humidity    : %.1f %%RH"
        ) % (env_data.co2, env_data.temperature, env_data.humidity)
    else:
        env_section = "\n\n<i>SCD30 not available</i>"

    text = "<b>Current Reading</b> - %s\n\n%s%s" % (now, pm_section, env_section)
    _send_message(text)


# ---------------------------------------------------------------------------
# Historical charts
# ---------------------------------------------------------------------------

def _cutoff():
    return (
        datetime.utcnow() - timedelta(hours=CHART_HOURS)
    ).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"


def fetch_pm_history():
    if not os.path.exists(config.DB_PATH):
        logger.warning("Database not found - skipping PM charts.")
        return [], [], [], []
    with sqlite3.connect(config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT timestamp, pm1_0_atm, pm2_5_atm, pm10_atm FROM measurements "
            "WHERE timestamp >= ? ORDER BY timestamp", (_cutoff(),)
        ).fetchall()
    if not rows:
        logger.warning("No PM data in the last %d hours.", CHART_HOURS)
        return [], [], [], []
    timestamps, pm1_0, pm2_5, pm10 = [], [], [], []
    for row in rows:
        timestamps.append(datetime.strptime(row["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
        pm1_0.append(row["pm1_0_atm"])
        pm2_5.append(row["pm2_5_atm"])
        pm10.append(row["pm10_atm"])
    return timestamps, pm1_0, pm2_5, pm10


def fetch_env_history():
    if not os.path.exists(config.DB_PATH):
        logger.warning("Database not found - skipping environment charts.")
        return [], [], [], []
    with sqlite3.connect(config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        rows = conn.execute(
            "SELECT timestamp, co2, temperature, humidity FROM environment "
            "WHERE timestamp >= ? ORDER BY timestamp", (_cutoff(),)
        ).fetchall()
    if not rows:
        logger.warning("No environment data in the last %d hours.", CHART_HOURS)
        return [], [], [], []
    timestamps, co2, temp, hum = [], [], [], []
    for row in rows:
        timestamps.append(datetime.strptime(row["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
        co2.append(row["co2"])
        temp.append(row["temperature"])
        hum.append(row["humidity"])
    return timestamps, co2, temp, hum


# ---------------------------------------------------------------------------
# Chart builders
# ---------------------------------------------------------------------------

def _period_label():
    now = datetime.now()
    return "%s-%s" % (
        (now - timedelta(hours=CHART_HOURS)).strftime("%H:%M"),
        now.strftime("%H:%M"),
    )


def make_chart(title, timestamps, values, threshold, color, ylabel):
    """Single max-threshold chart."""
    fig, ax = plt.subplots(figsize=(11, 4.5))
    ax.plot(timestamps, values, color=color, linewidth=1.8,
            marker="o", markersize=2.5, label="Measured")
    ax.fill_between(timestamps, values, threshold,
                    where=[v > threshold for v in values],
                    color="red", alpha=0.15, label="_nolegend_")
    ax.axhline(threshold, color="red", linewidth=1.2,
               linestyle="--", label="Limit (%s %s)" % (threshold, ylabel))
    ax.set_title(title, fontsize=13, fontweight="bold", pad=10)
    ax.set_xlabel("Time", fontsize=10)
    ax.set_ylabel(ylabel, fontsize=10)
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


def make_chart_range(title, timestamps, values, max_thresh, min_thresh, color, ylabel):
    """Min/max threshold chart."""
    fig, ax = plt.subplots(figsize=(11, 4.5))
    ax.plot(timestamps, values, color=color, linewidth=1.8,
            marker="o", markersize=2.5, label="Measured")
    if max_thresh is not None:
        ax.fill_between(timestamps, values, max_thresh,
                        where=[v > max_thresh for v in values],
                        color="red", alpha=0.15, label="_nolegend_")
        ax.axhline(max_thresh, color="red", linewidth=1.2,
                   linestyle="--", label="Max (%.1f %s)" % (max_thresh, ylabel))
    if min_thresh is not None:
        ax.fill_between(timestamps, values, min_thresh,
                        where=[v < min_thresh for v in values],
                        color="blue", alpha=0.15, label="_nolegend_")
        ax.axhline(min_thresh, color="blue", linewidth=1.2,
                   linestyle="--", label="Min (%.1f %s)" % (min_thresh, ylabel))
    ax.set_title(title, fontsize=13, fontweight="bold", pad=10)
    ax.set_xlabel("Time", fontsize=10)
    ax.set_ylabel(ylabel, fontsize=10)
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig.autofmt_xdate(rotation=45)
    all_limits = [v for v in [max_thresh, min_thresh] if v is not None]
    y_vals = values + all_limits
    y_min = min(y_vals) * 0.9 - 1 if y_vals else 0
    y_max = max(y_vals) * 1.1 + 1 if y_vals else 10
    ax.set_ylim(bottom=y_min, top=y_max)
    ax.grid(axis="y", linestyle=":", linewidth=0.7, alpha=0.7)
    ax.legend(fontsize=9)
    fig.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=130)
    plt.close(fig)
    buf.seek(0)
    return buf


def send_pm_charts(timestamps, pm1_0, pm2_5, pm10):
    period = _period_label()
    charts = [
        ("PM1.0", "Ultrafine particles (PM1.0)", pm1_0, config.THRESHOLDS["pm1_0_atm"], "#4C72B0"),
        ("PM2.5", "Fine particles (PM2.5)",       pm2_5, config.THRESHOLDS["pm2_5_atm"], "#DD8452"),
        ("PM10",  "Coarse particles (PM10)",       pm10,  config.THRESHOLDS["pm10_atm"],  "#C44E52"),
    ]
    for _, full_name, values, threshold, color in charts:
        buf = make_chart(full_name, timestamps, values, threshold, color, "ug/m3")
        _send_photo(buf, "%s - last %dh (%s)" % (full_name, CHART_HOURS, period))


def send_env_charts(timestamps, co2, temp, hum):
    period = _period_label()
    t = config.SCD30_THRESHOLDS
    charts = [
        ("CO2 concentration",   co2,  t["co2"]["max"],         None,                    "#5B8DB8", "ppm"),
        ("Temperature",         temp, t["temperature"]["max"], t["temperature"]["min"], "#E07B54", "C"),
        ("Relative Humidity",   hum,  t["humidity"]["max"],    t["humidity"]["min"],    "#6AAB6A", "%RH"),
    ]
    for full_name, values, max_thresh, min_thresh, color, unit in charts:
        buf = make_chart_range(full_name, timestamps, values, max_thresh, min_thresh, color, unit)
        _send_photo(buf, "%s - last %dh (%s)" % (full_name, CHART_HOURS, period))


# ---------------------------------------------------------------------------
# Main
# ---------------------------------------------------------------------------

if __name__ == "__main__":
    # 1. Read sensors
    try:
        pm_data = read_pms5003()
        logger.info("PM1.0=%d PM2.5=%d PM10=%d ug/m3", pm_data.pm1_0_atm, pm_data.pm2_5_atm, pm_data.pm10_atm)
    except PMS5003Error as exc:
        logger.error("PMS5003 error: %s", exc)
        sys.exit(1)

    env_data = None
    try:
        env_data = read_scd30()
        logger.info("CO2=%.1f ppm  Temp=%.1f C  Humidity=%.1f %%RH",
                    env_data.co2, env_data.temperature, env_data.humidity)
    except Exception as exc:
        logger.warning("SCD30 not available: %s", exc)

    # 2. Send current reading
    send_current(pm_data, env_data)

    # 3. Send historical charts
    timestamps, pm1_0, pm2_5, pm10 = fetch_pm_history()
    if timestamps:
        send_pm_charts(timestamps, pm1_0, pm2_5, pm10)

    env_ts, co2, temp, hum = fetch_env_history()
    if env_ts:
        send_env_charts(env_ts, co2, temp, hum)