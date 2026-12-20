"""The dedicated Shield store. Never opens the original Navigator database."""
from pathlib import Path
import sqlite3
from contextlib import closing
from sources import VENUE, SYMBOL

SCHEMA = """
CREATE TABLE IF NOT EXISTS klines (
  venue TEXT, symbol TEXT, interval TEXT, ts INTEGER,
  o REAL, h REAL, l REAL, c REAL, v REAL, qv REAL,
  PRIMARY KEY (venue, symbol, interval, ts)
);
CREATE TABLE IF NOT EXISTS evaluations (
  bar_end TEXT, rules_version TEXT, packet_hash TEXT, result TEXT,
  PRIMARY KEY (bar_end, rules_version)
);
"""


def save(directory, packet, rules_version=None, result=None):
    dest = Path(directory)/"vwap_shield.db"
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.is_symlink():
        raise ValueError("Refusing a linked database")
    with closing(sqlite3.connect(dest, timeout=15)) as db:
        db.executescript(SCHEMA)
        with db:
            for interval, rows in packet['candles'].items():
                db.executemany("INSERT OR REPLACE INTO klines VALUES (?,?,?,?,?,?,?,?,?,?)",
                               [(VENUE,SYMBOL,interval,*r) for r in rows])
            if result is not None:
                db.execute("INSERT OR REPLACE INTO evaluations VALUES (?,?,?,?)",
                           (packet['assessed_close_utc'],rules_version,packet['sha256'],result))
