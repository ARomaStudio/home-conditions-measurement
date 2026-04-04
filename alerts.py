"""
Telegram alerts for threshold breaches.

Credentials are read from environment variables:
  TELEGRAM_BOT_TOKEN  - token from @BotFather
  TELEGRAM_CHAT_ID    - your personal or group chat ID

A per-metric cooldown (config.ALERT_COOLDOWN_SECONDS) prevents
repeated messages while the sensor stays above the threshold.
"""

import os
import logging
import urllib2
import json
from datetime import datetime

import config
from pms5003 import PMS5003Data

logger = logging.getLogger(__name__)

_last_alert_sent = {}

_METRIC_LABELS = {
    "pm1_0_atm": "PM1.0 (atmospheric)",
    "pm2_5_atm": "PM2.5 (atmospheric)",
    "pm10_atm":  "PM10  (atmospheric)",
}


def check_and_alert(data):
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
    now = datetime.utcnow()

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


def _get_chat_ids():
    ids = list(config.TELEGRAM_CHAT_IDS)
    env_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env_id and env_id not in ids:
        ids.append(env_id)
    return ids


def _send_telegram(breaches, data, timestamp):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_ids = _get_chat_ids()

    if not token or not chat_ids:
        logger.error(
            "Cannot send alert: TELEGRAM_BOT_TOKEN not set or no chat IDs configured."
        )
        return

    text = _build_message(breaches, data, timestamp)
    url = "https://api.telegram.org/bot%s/sendMessage" % token

    for chat_id in chat_ids:
        payload = json.dumps({
            "chat_id": chat_id,
            "text": text,
            "parse_mode": "HTML",
        })
        req = urllib2.Request(
            url,
            data=payload,
            headers={"Content-Type": "application/json"},
        )
        try:
            resp = urllib2.urlopen(req, timeout=10)
            if resp.getcode() == 200:
                logger.info("Telegram alert sent to chat %s", chat_id)
            else:
                logger.error("Telegram API returned status %d for chat %s", resp.getcode(), chat_id)
            resp.close()
        except urllib2.URLError as exc:
            logger.error("Failed to send Telegram alert to chat %s: %s", chat_id, exc)


def _build_message(breaches, data, timestamp):
    ts_str = timestamp.strftime("%Y-%m-%d %H:%M:%S UTC")

    breach_lines = "\n".join(
        "  - <b>%s</b>: %s ug/m3  (limit: %s ug/m3)" % (_METRIC_LABELS[key], value, threshold)
        for key, value, threshold in breaches
    )

    return (
        "<b>Air Quality Alert</b> - %s\n"
        "\n"
        "Threshold exceeded:\n"
        "%s\n"
        "\n"
        "<b>Full reading:</b>\n"
        "  PM1.0 std/atm: %s / %s ug/m3\n"
        "  PM2.5 std/atm: %s / %s ug/m3\n"
        "  PM10  std/atm: %s / %s ug/m3\n"
        "\n"
        "  Particles per 0.1 L:\n"
        "    &gt;0.3 um: %s\n"
        "    &gt;0.5 um: %s\n"
        "    &gt;1.0 um: %s\n"
        "    &gt;2.5 um: %s\n"
        "    &gt;5.0 um: %s\n"
        "    &gt;10  um: %s"
    ) % (
        ts_str,
        breach_lines,
        data.pm1_0_std, data.pm1_0_atm,
        data.pm2_5_std, data.pm2_5_atm,
        data.pm10_std, data.pm10_atm,
        data.particles_0_3um,
        data.particles_0_5um,
        data.particles_1_0um,
        data.particles_2_5um,
        data.particles_5_0um,
        data.particles_10um,
    )