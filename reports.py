"""
Twice-daily report: PM1.0/PM2.5/PM10 + CO2/Temperature/Humidity charts
covering the last 12 hours, sent as photos to Telegram at 08:00 and 20:00.
"""

import io
import logging
import os
import sqlite3
import uuid
import urllib2
from datetime import datetime, timedelta

import matplotlib
matplotlib.use("Agg")   # non-interactive - no display needed on the Pi
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

import config

logger = logging.getLogger(__name__)

REPORT_HOURS = (8, 20)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def is_report_due(last_sent, now):
    if now.hour not in REPORT_HOURS:
        return False
    today = now.date().isoformat()
    return last_sent.get(now.hour) != today


def generate_and_send(now):
    """Build and send all charts. Called when a report is due."""
    period_label = "%s-%s" % (
        (now - timedelta(hours=12)).strftime("%H:%M"),
        now.strftime("%H:%M"),
    )

    # --- PMS5003 charts ---
    rows = _fetch_last_12h()
    if rows:
        timestamps, pm1_0, pm2_5, pm10 = _unpack_pm(rows)
        pm_charts = [
            ("PM1.0", "Ultrafine particles (PM1.0)", pm1_0, config.THRESHOLDS["pm1_0_atm"], "#4C72B0"),
            ("PM2.5", "Fine particles (PM2.5)",       pm2_5, config.THRESHOLDS["pm2_5_atm"], "#DD8452"),
            ("PM10",  "Coarse particles (PM10)",       pm10,  config.THRESHOLDS["pm10_atm"],  "#C44E52"),
        ]
        for short_name, full_name, values, threshold, color in pm_charts:
            caption = "%s - last 12 h (%s)" % (full_name, period_label)
            buf = _make_chart(full_name, timestamps, values, threshold, color, "ug/m3")
            _send_photo(buf, caption)
            logger.info("Report chart sent: %s", short_name)
    else:
        logger.warning("PM report skipped - no data in the last 12 hours.")

    # --- SCD30 charts ---
    env_rows = _fetch_env_last_12h()
    if env_rows:
        env_ts, co2, temp, hum = _unpack_env(env_rows)
        t = config.SCD30_THRESHOLDS
        env_charts = [
            ("CO2",         "CO2 concentration",    co2,  t["co2"]["max"],         None,                    "#5B8DB8", "ppm"),
            ("Temperature", "Temperature",           temp, t["temperature"]["max"], t["temperature"]["min"], "#E07B54", "C"),
            ("Humidity",    "Relative Humidity",     hum,  t["humidity"]["max"],    t["humidity"]["min"],    "#6AAB6A", "%RH"),
        ]
        for short_name, full_name, values, max_thresh, min_thresh, color, unit in env_charts:
            caption = "%s - last 12 h (%s)" % (full_name, period_label)
            buf = _make_chart_range(full_name, env_ts, values, max_thresh, min_thresh, color, unit)
            _send_photo(buf, caption)
            logger.info("Report chart sent: %s", short_name)
    else:
        logger.warning("Environment report skipped - no SCD30 data in the last 12 hours.")


# ---------------------------------------------------------------------------
# PMS5003 data helpers
# ---------------------------------------------------------------------------

def _fetch_last_12h():
    cutoff = (datetime.utcnow() - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"
    with sqlite3.connect(config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            """
            SELECT timestamp, pm1_0_atm, pm2_5_atm, pm10_atm
              FROM measurements
             WHERE timestamp >= ?
             ORDER BY timestamp
            """,
            (cutoff,),
        ).fetchall()


def _unpack_pm(rows):
    timestamps, pm1_0, pm2_5, pm10 = [], [], [], []
    for row in rows:
        timestamps.append(datetime.strptime(row["timestamp"][:19], "%Y-%m-%dT%H:%M:%S"))
        pm1_0.append(row["pm1_0_atm"])
        pm2_5.append(row["pm2_5_atm"])
        pm10.append(row["pm10_atm"])
    return timestamps, pm1_0, pm2_5, pm10


# ---------------------------------------------------------------------------
# SCD30 data helpers
# ---------------------------------------------------------------------------

def _fetch_env_last_12h():
    cutoff = (datetime.utcnow() - timedelta(hours=12)).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"
    with sqlite3.connect(config.DB_PATH) as conn:
        conn.row_factory = sqlite3.Row
        return conn.execute(
            """
            SELECT timestamp, co2, temperature, humidity
              FROM environment
             WHERE timestamp >= ?
             ORDER BY timestamp
            """,
            (cutoff,),
        ).fetchall()


def _unpack_env(rows):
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

def _make_chart(title, timestamps, values, threshold, color, ylabel):
    """Single max-threshold chart (used for PM sensors)."""
    fig, ax = plt.subplots(figsize=(11, 4.5))

    ax.plot(timestamps, values, color=color, linewidth=1.8,
            marker="o", markersize=2.5, label="Measured")
    ax.fill_between(
        timestamps, values, threshold,
        where=[v > threshold for v in values],
        color="red", alpha=0.15, label="_nolegend_",
    )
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


def _make_chart_range(title, timestamps, values, max_thresh, min_thresh, color, ylabel):
    """Min/max threshold chart (used for CO2, temperature, humidity)."""
    fig, ax = plt.subplots(figsize=(11, 4.5))

    ax.plot(timestamps, values, color=color, linewidth=1.8,
            marker="o", markersize=2.5, label="Measured")

    # Shade above max threshold
    if max_thresh is not None:
        ax.fill_between(timestamps, values, max_thresh,
                        where=[v > max_thresh for v in values],
                        color="red", alpha=0.15, label="_nolegend_")
        ax.axhline(max_thresh, color="red", linewidth=1.2,
                   linestyle="--", label="Max (%.1f %s)" % (max_thresh, ylabel))

    # Shade below min threshold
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


# ---------------------------------------------------------------------------
# Telegram sender
# ---------------------------------------------------------------------------

def _get_chat_ids():
    ids = list(config.TELEGRAM_CHAT_IDS)
    env_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env_id and env_id not in ids:
        ids.append(env_id)
    return ids


def _send_photo(image_buf, caption):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_ids = _get_chat_ids()

    if not token or not chat_ids:
        logger.error("Cannot send report: TELEGRAM_BOT_TOKEN not set or no chat IDs configured.")
        return

    image_data = image_buf.read()
    url = "https://api.telegram.org/bot%s/sendPhoto" % token

    for chat_id in chat_ids:
        boundary = uuid.uuid4().hex
        body = _build_multipart(boundary, chat_id, caption, image_data)
        req = urllib2.Request(
            url, data=body,
            headers={"Content-Type": "multipart/form-data; boundary=%s" % boundary},
        )
        try:
            resp = urllib2.urlopen(req, timeout=30)
            if resp.getcode() == 200:
                logger.debug("Photo delivered to chat %s (caption: %s)", chat_id, caption)
            else:
                logger.error("Telegram API returned status %d for chat %s", resp.getcode(), chat_id)
            resp.close()
        except urllib2.URLError as exc:
            logger.error("Failed to send report photo to chat %s: %s", chat_id, exc)


def _build_multipart(boundary, chat_id, caption, image_data):
    b = boundary.encode()

    def field(name, value):
        return (
            b"--" + b + b"\r\n"
            b'Content-Disposition: form-data; name="' + name.encode() + b'"\r\n\r\n'
            + value.encode() + b"\r\n"
        )

    return (
        field("chat_id", chat_id)
        + field("caption", caption)
        + (
            b"--" + b + b"\r\n"
            b'Content-Disposition: form-data; name="photo"; filename="chart.png"\r\n'
            b"Content-Type: image/png\r\n\r\n"
            + image_data + b"\r\n"
        )
        + b"--" + b + b"--\r\n"
    )