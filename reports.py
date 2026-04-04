"""
Twice-daily air quality report: 3 charts (PM1.0 / PM2.5 / PM10) covering
the last 12 hours, sent as photos to Telegram.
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

# Report is sent at these local hours (24-h).
REPORT_HOURS = (8, 20)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def is_report_due(last_sent, now):
    """
    Return True if a report should be sent right now.
    last_sent maps hour -> ISO date string of the last send for that slot.
    """
    if now.hour not in REPORT_HOURS:
        return False
    today = now.date().isoformat()
    return last_sent.get(now.hour) != today


def generate_and_send(now):
    """Build and send the three PM charts. Called when a report is due."""
    rows = _fetch_last_12h()
    if not rows:
        logger.warning("Report skipped - no data in the last 12 hours.")
        return

    timestamps, pm1_0, pm2_5, pm10 = _unpack(rows)
    period_label = "%s-%s" % (
        (now - timedelta(hours=12)).strftime("%H:%M"),
        now.strftime("%H:%M"),
    )

    charts = [
        ("PM1.0", "Ultrafine particles (PM1.0)", pm1_0, config.THRESHOLDS["pm1_0_atm"], "#4C72B0"),
        ("PM2.5", "Fine particles (PM2.5)",       pm2_5, config.THRESHOLDS["pm2_5_atm"], "#DD8452"),
        ("PM10",  "Coarse particles (PM10)",       pm10,  config.THRESHOLDS["pm10_atm"],  "#C44E52"),
    ]

    for short_name, full_name, values, threshold, color in charts:
        caption = "%s - last 12 h (%s)" % (full_name, period_label)
        image_buf = _make_chart(full_name, timestamps, values, threshold, color)
        _send_photo(image_buf, caption)
        logger.info("Report chart sent: %s", short_name)


# ---------------------------------------------------------------------------
# Data helpers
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


def _unpack(rows):
    timestamps, pm1_0, pm2_5, pm10 = [], [], [], []
    for row in rows:
        ts = datetime.strptime(row["timestamp"][:19], "%Y-%m-%dT%H:%M:%S")
        timestamps.append(ts)
        pm1_0.append(row["pm1_0_atm"])
        pm2_5.append(row["pm2_5_atm"])
        pm10.append(row["pm10_atm"])
    return timestamps, pm1_0, pm2_5, pm10


# ---------------------------------------------------------------------------
# Chart builder
# ---------------------------------------------------------------------------

def _make_chart(title, timestamps, values, threshold, color):
    fig, ax = plt.subplots(figsize=(11, 4.5))

    # Actual measurements
    ax.plot(timestamps, values, color=color, linewidth=1.8,
            marker="o", markersize=2.5, label="Measured (atmospheric)")

    # Shade the area above the threshold in light red
    ax.fill_between(
        timestamps, values, threshold,
        where=[v > threshold for v in values],
        color="red", alpha=0.15, label="_nolegend_",
    )

    # WHO optimal threshold line
    ax.axhline(
        threshold, color="red", linewidth=1.2,
        linestyle="--", label="WHO limit (%s ug/m3)" % threshold,
    )

    # Axes labels and title
    ax.set_title(title, fontsize=13, fontweight="bold", pad=10)
    ax.set_xlabel("Time", fontsize=10)
    ax.set_ylabel("ug/m3", fontsize=10)

    # X-axis: show HH:MM ticks
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig.autofmt_xdate(rotation=45)

    # Y-axis: always start at 0, add 20 % headroom above max
    y_max = (max(values) if values else 0)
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
            url,
            data=body,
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

    parts = (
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
    return parts