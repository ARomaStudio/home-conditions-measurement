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

logger = logging.getLogger(__name__)

_last_alert_sent = {}

_PM_LABELS = {
    "pm1_0_atm": "PM1.0 (atmospheric)",
    "pm2_5_atm": "PM2.5 (atmospheric)",
    "pm10_atm":  "PM10  (atmospheric)",
}

_SCD30_LABELS = {
    "co2":         ("CO2",         "ppm"),
    "temperature": ("Temperature", "C"),
    "humidity":    ("Humidity",    "%RH"),
}


# ---------------------------------------------------------------------------
# PMS5003 alerts
# ---------------------------------------------------------------------------

def check_and_alert(data):
    """Check PM thresholds and send Telegram alert if any are breached."""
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

    _send_pm_telegram(breaches, data, now)
    for key, _, _ in breaches:
        _last_alert_sent[key] = now


# ---------------------------------------------------------------------------
# SCD30 alerts
# ---------------------------------------------------------------------------

def check_and_alert_scd30(data):
    """Check CO2/temperature/humidity thresholds and send alert if breached."""
    values = {
        "co2":         data.co2,
        "temperature": data.temperature,
        "humidity":    data.humidity,
    }

    breaches = []
    now = datetime.utcnow()

    for key, value in values.items():
        limits = config.SCD30_THRESHOLDS.get(key, {})
        breach_dir = None

        if "max" in limits and value > limits["max"]:
            breach_dir = "high"
            limit_val = limits["max"]
        elif "min" in limits and value < limits["min"]:
            breach_dir = "low"
            limit_val = limits["min"]
        else:
            continue

        alert_key = "scd30_" + key
        last_sent = _last_alert_sent.get(alert_key)
        if last_sent is not None:
            elapsed = (now - last_sent).total_seconds()
            if elapsed < config.ALERT_COOLDOWN_SECONDS:
                logger.debug(
                    "SCD30 alert suppressed for %s (cooldown: %.0fs remaining)",
                    key, config.ALERT_COOLDOWN_SECONDS - elapsed,
                )
                continue

        breaches.append((key, value, breach_dir, limit_val))

    if not breaches:
        return

    _send_scd30_telegram(breaches, data, now)
    for key, _, _, _ in breaches:
        _last_alert_sent["scd30_" + key] = now


# ---------------------------------------------------------------------------
# Shared Telegram helpers
# ---------------------------------------------------------------------------

def _get_chat_ids():
    ids = list(config.TELEGRAM_CHAT_IDS)
    env_id = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    if env_id and env_id not in ids:
        ids.append(env_id)
    return ids


def _post_message(token, text):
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
            if resp.getcode() == 200:
                logger.info("Telegram alert sent to chat %s", chat_id)
            else:
                logger.error("Telegram API returned status %d for chat %s", resp.getcode(), chat_id)
            resp.close()
        except urllib2.URLError as exc:
            logger.error("Failed to send Telegram alert to chat %s: %s", chat_id, exc)


def _send_pm_telegram(breaches, data, timestamp):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_ids = _get_chat_ids()
    if not token or not chat_ids:
        logger.error("Cannot send alert: TELEGRAM_BOT_TOKEN not set or no chat IDs configured.")
        return

    ts_str = timestamp.strftime("%Y-%m-%d %H:%M:%S UTC")
    breach_lines = "\n".join(
        "  - <b>%s</b>: %s ug/m3  (limit: %s ug/m3)" % (_PM_LABELS[key], value, threshold)
        for key, value, threshold in breaches
    )
    text = (
        "<b>Air Quality Alert</b> - %s\n"
        "\n"
        "Threshold exceeded:\n"
        "%s\n"
        "\n"
        "<b>Full reading:</b>\n"
        "  PM1.0: %s ug/m3\n"
        "  PM2.5: %s ug/m3\n"
        "  PM10 : %s ug/m3"
    ) % (
        ts_str, breach_lines,
        data.pm1_0_atm, data.pm2_5_atm, data.pm10_atm,
    )
    _post_message(token, text)


def _send_scd30_telegram(breaches, data, timestamp):
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat_ids = _get_chat_ids()
    if not token or not chat_ids:
        logger.error("Cannot send SCD30 alert: TELEGRAM_BOT_TOKEN not set or no chat IDs configured.")
        return

    ts_str = timestamp.strftime("%Y-%m-%d %H:%M:%S UTC")
    breach_lines = "\n".join(
        "  - <b>%s</b>: %.1f %s  (%s limit: %.1f %s)" % (
            _SCD30_LABELS[key][0], value, _SCD30_LABELS[key][1],
            breach_dir, limit_val, _SCD30_LABELS[key][1],
        )
        for key, value, breach_dir, limit_val in breaches
    )
    text = (
        "<b>Environment Alert</b> - %s\n"
        "\n"
        "Threshold breached:\n"
        "%s\n"
        "\n"
        "<b>Full reading:</b>\n"
        "  CO2         : %.1f ppm\n"
        "  Temperature : %.1f C\n"
        "  Humidity    : %.1f %%RH"
    ) % (
        ts_str, breach_lines,
        data.co2, data.temperature, data.humidity,
    )
    _post_message(token, text)