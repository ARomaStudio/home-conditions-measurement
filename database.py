"""
SQLite storage for PMS5003 readings.

Schema
------
measurements
  id            INTEGER  PK autoincrement
  timestamp     TEXT     ISO-8601 UTC, indexed
  pm1_0_std     INTEGER  μg/m³  standard (CF=1)
  pm2_5_std     INTEGER  μg/m³  standard
  pm10_std      INTEGER  μg/m³  standard
  pm1_0_atm     INTEGER  μg/m³  atmospheric
  pm2_5_atm     INTEGER  μg/m³  atmospheric
  pm10_atm      INTEGER  μg/m³  atmospheric
  p_0_3um       INTEGER  particles >0.3 μm per 0.1 L
  p_0_5um       INTEGER  particles >0.5 μm per 0.1 L
  p_1_0um       INTEGER  particles >1.0 μm per 0.1 L
  p_2_5um       INTEGER  particles >2.5 μm per 0.1 L
  p_5_0um       INTEGER  particles >5.0 μm per 0.1 L
  p_10um        INTEGER  particles >10  μm per 0.1 L
"""

import sqlite3
from datetime import datetime, timezone, timedelta

import config
from pms5003 import PMS5003Data


def _connect(path: str) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.execute("PRAGMA journal_mode=WAL")   # safe for concurrent reads
    return conn


def init_db(path: str = config.DB_PATH) -> None:
    """Create the table and index if they do not exist yet."""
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


def save(data: PMS5003Data, path: str = config.DB_PATH) -> None:
    """Insert one reading with the current UTC timestamp."""
    ts = datetime.now(timezone.utc).isoformat()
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


def purge_old_records(path: str = config.DB_PATH) -> int:
    """
    Delete records older than RETENTION_DAYS.
    Returns the number of rows deleted.
    """
    cutoff = (
        datetime.now(timezone.utc) - timedelta(days=config.RETENTION_DAYS)
    ).isoformat()
    with _connect(path) as conn:
        cursor = conn.execute(
            "DELETE FROM measurements WHERE timestamp < ?", (cutoff,)
        )
        return cursor.rowcount
