"""
Telegram alerts for threshold breaches.

Credentials are read from environment variables:
  TELEGRAM_BOT_TOKEN  — token from @BotFather
  TELEGRAM_CHAT_ID    — your personal or group chat ID

A per-metric cooldown (config.ALERT_COOLDOWN_SECONDS) prevents
repeated messages while the sensor stays above the threshold.
"""

import os
import logging
import urllib.request
import urllib.parse
import urllib.error
import json
from datetime import datetime, timezone

import config
from pms5003 import PMS5003Data

logger = logging.getLogger(__name__)

_last_alert_sent: dict[str, datetime] = {}

_METRIC_LABELS = {
    "pm1_0_atm": "PM1.0 (atmospheric)",
    "pm2_5_atm": "PM2.5 (atmospheric)",
    "pm10_atm":  "PM10  (atmospheric)",
}


def check_and_alert(data: PMS5003Data) -> None:
    """
    Compare the reading against thresholds and send a Telegram message for
    any metric that is over the limit and outside the cooldown window.
    """
    values = {
        "pm1_0_atm": data.pm1_0_atm,
        "pm2_5_atm": data.pm2_5_atm,
        "pm10_atm":  data.pm10_atm,
    }

    breaches = []
    now = datetime.now(timezone.utc)

    for key, value in values.items():
        threshold = config.THRESHOLDS.get(key)
        if threshold is None or value <= threshold:
            continue

        last_sent = _last_alert_sent.get(key)
        if last_sent is not None:
            elapsed = (now - last_sent).total_seconds()
            if elapsed < config.ALERT_COOLDOWN_SECONDS:
                logger.debug(
                    "Alert suppressed for %s (cooldown: %.0fs remaining)",
                    key, config.ALERT_COOLDOWN_SECONDS - elapsed,
                )
                continue

        breaches.append((key, value, threshold))

    if not breaches:
        return

    _send_telegram(breaches, data, now)
    for key, _, _ in breaches:
        _last_alert_sent[key] = now


def _send_telegram(
    breaches: list[tuple[str, float, float]],
    data: PMS5003Data,
    timestamp: datetime,
) -> None:
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_id = os.environ.get("TELEGRAM_CHAT_ID")

    if not token or not chat_id:
        logger.error(
            "Cannot send alert: TELEGRAM_BOT_TOKEN or TELEGRAM_CHAT_ID is not set."
        )
        return

    text = _build_message(breaches, data, timestamp)
    url = f"https://api.telegram.org/bot{token}/sendMessage"
    payload = json.dumps({
        "chat_id": chat_id,
        "text": text,
        "parse_mode": "HTML",
    }).encode()

    req = urllib.request.Request(
        url,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )

    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            if resp.status == 200:
                logger.info("Telegram alert sent to chat %s", chat_id)
            else:
                logger.error("Telegram API returned status %d", resp.status)
    except urllib.error.URLError as exc:
        logger.error("Failed to send Telegram alert: %s", exc)


def _build_message(
    breaches: list[tuple[str, float, float]],
    data: PMS5003Data,
    timestamp: datetime,
) -> str:
    ts_str = timestamp.strftime("%Y-%m-%d %H:%M:%S UTC")

    breach_lines = "\n".join(
        f"  • <b>{_METRIC_LABELS[key]}</b>: {value} μg/m³  (limit: {threshold} μg/m³)"
        for key, value, threshold in breaches
    )

    return (
        f"<b>Air Quality Alert</b> — {ts_str}\n"
        f"\n"
        f"Threshold exceeded:\n"
        f"{breach_lines}\n"
        f"\n"
        f"<b>Full reading:</b>\n"
        f"  PM1.0 std/atm: {data.pm1_0_std} / {data.pm1_0_atm} μg/m³\n"
        f"  PM2.5 std/atm: {data.pm2_5_std} / {data.pm2_5_atm} μg/m³\n"
        f"  PM10  std/atm: {data.pm10_std} / {data.pm10_atm} μg/m³\n"
        f"\n"
        f"  Particles per 0.1 L:\n"
        f"    &gt;0.3 μm: {data.particles_0_3um}\n"
        f"    &gt;0.5 μm: {data.particles_0_5um}\n"
        f"    &gt;1.0 μm: {data.particles_1_0um}\n"
        f"    &gt;2.5 μm: {data.particles_2_5um}\n"
        f"    &gt;5.0 μm: {data.particles_5_0um}\n"
        f"    &gt;10  μm: {data.particles_10um}"
    )
