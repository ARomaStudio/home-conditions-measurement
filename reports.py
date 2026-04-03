"""
Twice-daily air quality report: 3 charts (PM1.0 / PM2.5 / PM10) covering
the last 12 hours, sent as photos to Telegram.
"""

import io
import logging
import os
import sqlite3
import uuid
import urllib.request
import urllib.error
from datetime import datetime, timezone, timedelta

import matplotlib
matplotlib.use("Agg")   # non-interactive — no display needed on the Pi
import matplotlib.pyplot as plt
import matplotlib.dates as mdates

import config

logger = logging.getLogger(__name__)

# Report is sent at these local hours (24-h).
REPORT_HOURS = (8, 20)


# ---------------------------------------------------------------------------
# Public API
# ---------------------------------------------------------------------------

def is_report_due(last_sent: dict[int, str], now: datetime) -> bool:
    """
    Return True if a report should be sent right now.
    `last_sent` maps hour → ISO date string of the last send for that slot.
    """
    if now.hour not in REPORT_HOURS:
        return False
    today = now.date().isoformat()
    return last_sent.get(now.hour) != today


def generate_and_send(now: datetime) -> None:
    """Build and send the three PM charts. Called when a report is due."""
    rows = _fetch_last_12h()
    if not rows:
        logger.warning("Report skipped — no data in the last 12 hours.")
        return

    timestamps, pm1_0, pm2_5, pm10 = _unpack(rows)
    period_label = f"{(now - timedelta(hours=12)).strftime('%H:%M')}–{now.strftime('%H:%M')}"

    charts = [
        ("PM1.0", "Ultrafine particles (PM1.0)", pm1_0, config.THRESHOLDS["pm1_0_atm"], "#4C72B0"),
        ("PM2.5", "Fine particles (PM2.5)",       pm2_5, config.THRESHOLDS["pm2_5_atm"], "#DD8452"),
        ("PM10",  "Coarse particles (PM10)",       pm10,  config.THRESHOLDS["pm10_atm"],  "#C44E52"),
    ]

    for short_name, full_name, values, threshold, color in charts:
        caption = f"{full_name} — last 12 h ({period_label})"
        image_buf = _make_chart(full_name, timestamps, values, threshold, color)
        _send_photo(image_buf, caption)
        logger.info("Report chart sent: %s", short_name)


# ---------------------------------------------------------------------------
# Data helpers
# ---------------------------------------------------------------------------

def _fetch_last_12h() -> list[tuple]:
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=12)).isoformat()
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
        timestamps.append(datetime.fromisoformat(row["timestamp"]))
        pm1_0.append(row["pm1_0_atm"])
        pm2_5.append(row["pm2_5_atm"])
        pm10.append(row["pm10_atm"])
    return timestamps, pm1_0, pm2_5, pm10


# ---------------------------------------------------------------------------
# Chart builder
# ---------------------------------------------------------------------------

def _make_chart(
    title: str,
    timestamps: list[datetime],
    values: list[float],
    threshold: float,
    color: str,
) -> io.BytesIO:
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
        linestyle="--", label=f"WHO limit ({threshold} μg/m³)",
    )

    # Axes labels and title
    ax.set_title(title, fontsize=13, fontweight="bold", pad=10)
    ax.set_xlabel("Time", fontsize=10)
    ax.set_ylabel("μg/m³", fontsize=10)

    # X-axis: show HH:MM ticks
    ax.xaxis.set_major_formatter(mdates.DateFormatter("%H:%M"))
    ax.xaxis.set_major_locator(mdates.HourLocator(interval=1))
    fig.autofmt_xdate(rotation=45)

    # Y-axis: always start at 0, add 20 % headroom above max
    y_max = max(max(values, default=0), threshold) * 1.25 + 2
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

def _send_photo(image_buf: io.BytesIO, caption: str) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        logger.error("Cannot send report: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID not set.")
        return

    boundary = uuid.uuid4().hex
    body = _build_multipart(boundary, chat_id, caption, image_buf.read())

    url = f"https://api.telegram.org/bot{token}/sendPhoto"
    req = urllib.request.Request(
        url,
        data=body,
        headers={"Content-Type": f"multipart/form-data; boundary={boundary}"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=30) as resp:
            if resp.status == 200:
                logger.debug("Photo delivered (caption: %s)", caption)
            else:
                logger.error("Telegram API returned status %d", resp.status)
    except urllib.error.URLError as exc:
        logger.error("Failed to send report photo: %s", exc)


def _build_multipart(boundary: str, chat_id: str, caption: str, image_data: bytes) -> bytes:
    b = boundary.encode()

    def field(name: str, value: str) -> bytes:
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
