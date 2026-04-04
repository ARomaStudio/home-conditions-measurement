"""
SQLite storage for PMS5003 and SCD30 readings.

Schema
------
measurements
  id            INTEGER  PK autoincrement
  timestamp     TEXT     ISO-8601 UTC, indexed
  pm1_0_std     INTEGER  ug/m3  standard (CF=1)
  pm2_5_std     INTEGER  ug/m3  standard
  pm10_std      INTEGER  ug/m3  standard
  pm1_0_atm     INTEGER  ug/m3  atmospheric
  pm2_5_atm     INTEGER  ug/m3  atmospheric
  pm10_atm      INTEGER  ug/m3  atmospheric
  p_0_3um       INTEGER  particles >0.3 um per 0.1 L
  p_0_5um       INTEGER  particles >0.5 um per 0.1 L
  p_1_0um       INTEGER  particles >1.0 um per 0.1 L
  p_2_5um       INTEGER  particles >2.5 um per 0.1 L
  p_5_0um       INTEGER  particles >5.0 um per 0.1 L
  p_10um        INTEGER  particles >10  um per 0.1 L

environment
  id            INTEGER  PK autoincrement
  timestamp     TEXT     ISO-8601 UTC, indexed
  co2           REAL     ppm
  temperature   REAL     Celsius
  humidity      REAL     %RH
"""

import sqlite3
from datetime import datetime, timedelta

import config


def _utc_now_str():
    return datetime.utcnow().strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"


def _connect(path):
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")   # safe for concurrent reads
    return conn


def init_db(path=config.DB_PATH):
    """Create tables and indexes if they do not exist yet."""
    with _connect(path) as conn:
        conn.execute("""
            CREATE TABLE IF NOT EXISTS measurements (
                id        INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp TEXT    NOT NULL,
                pm1_0_std INTEGER NOT NULL,
                pm2_5_std INTEGER NOT NULL,
                pm10_std  INTEGER NOT NULL,
                pm1_0_atm INTEGER NOT NULL,
                pm2_5_atm INTEGER NOT NULL,
                pm10_atm  INTEGER NOT NULL,
                p_0_3um   INTEGER NOT NULL,
                p_0_5um   INTEGER NOT NULL,
                p_1_0um   INTEGER NOT NULL,
                p_2_5um   INTEGER NOT NULL,
                p_5_0um   INTEGER NOT NULL,
                p_10um    INTEGER NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_timestamp ON measurements (timestamp)
        """)
        conn.execute("""
            CREATE TABLE IF NOT EXISTS environment (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                timestamp   TEXT    NOT NULL,
                co2         REAL    NOT NULL,
                temperature REAL    NOT NULL,
                humidity    REAL    NOT NULL
            )
        """)
        conn.execute("""
            CREATE INDEX IF NOT EXISTS idx_env_timestamp ON environment (timestamp)
        """)


def save(data, path=config.DB_PATH):
    """Insert one PMS5003 reading with the current UTC timestamp."""
    ts = _utc_now_str()
    with _connect(path) as conn:
        conn.execute(
            """
            INSERT INTO measurements (
                timestamp,
                pm1_0_std, pm2_5_std, pm10_std,
                pm1_0_atm, pm2_5_atm, pm10_atm,
                p_0_3um, p_0_5um, p_1_0um, p_2_5um, p_5_0um, p_10um
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                ts,
                data.pm1_0_std, data.pm2_5_std, data.pm10_std,
                data.pm1_0_atm, data.pm2_5_atm, data.pm10_atm,
                data.particles_0_3um, data.particles_0_5um, data.particles_1_0um,
                data.particles_2_5um, data.particles_5_0um, data.particles_10um,
            ),
        )


def save_environment(data, path=config.DB_PATH):
    """Insert one SCD30 reading with the current UTC timestamp."""
    ts = _utc_now_str()
    with _connect(path) as conn:
        conn.execute(
            "INSERT INTO environment (timestamp, co2, temperature, humidity) VALUES (?, ?, ?, ?)",
            (ts, data.co2, data.temperature, data.humidity),
        )


def purge_old_records(path=config.DB_PATH):
    """
    Delete records older than RETENTION_DAYS from both tables.
    Returns the total number of rows deleted.
    """
    cutoff = (
        datetime.utcnow() - timedelta(days=config.RETENTION_DAYS)
    ).strftime("%Y-%m-%dT%H:%M:%S") + "+00:00"
    with _connect(path) as conn:
        c1 = conn.execute("DELETE FROM measurements WHERE timestamp < ?", (cutoff,))
        c2 = conn.execute("DELETE FROM environment WHERE timestamp < ?", (cutoff,))
        return c1.rowcount + c2.rowcount