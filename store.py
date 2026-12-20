"""BTC AI Navigator store — SQLite store with safe concurrency, upserts, and pruning.

Stores closed UTC klines (with quote volume and spot taker-buy volume),
settled 8h funding history, multi-venue open interest, perp taker flow,
macro series, stablecoin supply, on-chain series, ETF flows, hourly snapshots,
and build logs.
"""
import json
import os
import sqlite3

SCHEMA = """
CREATE TABLE IF NOT EXISTS klines (
  venue TEXT, symbol TEXT, interval TEXT, ts INTEGER,
  o REAL, h REAL, l REAL, c REAL, v REAL,
  qv REAL DEFAULT 0.0, tbv REAL DEFAULT 0.0,
  PRIMARY KEY (venue, symbol, interval, ts)
);
CREATE TABLE IF NOT EXISTS funding (
  venue TEXT, symbol TEXT, ts INTEGER, rate_pct REAL,
  PRIMARY KEY (venue, symbol, ts)
);
CREATE TABLE IF NOT EXISTS open_interest (
  venue TEXT, symbol TEXT, ts INTEGER, oi_btc REAL, oi_usd REAL,
  PRIMARY KEY (venue, symbol, ts)
);
CREATE TABLE IF NOT EXISTS perp_taker (
  venue TEXT, symbol TEXT, interval TEXT, ts INTEGER,
  sell_btc REAL, buy_btc REAL,
  PRIMARY KEY (venue, symbol, interval, ts)
);
CREATE TABLE IF NOT EXISTS macro (
  series_id TEXT, ts INTEGER, value REAL,
  PRIMARY KEY (series_id, ts)
);
CREATE TABLE IF NOT EXISTS stablecoin (
  asset TEXT, ts INTEGER, supply_usd REAL,
  PRIMARY KEY (asset, ts)
);
CREATE TABLE IF NOT EXISTS onchain (
  metric TEXT, ts INTEGER, value REAL,
  PRIMARY KEY (metric, ts)
);
CREATE TABLE IF NOT EXISTS etf_flows (
  source TEXT, ts INTEGER, netflow_usd REAL,
  PRIMARY KEY (source, ts)
);
CREATE TABLE IF NOT EXISTS builds (
  ts INTEGER PRIMARY KEY, status TEXT, pack_bytes INTEGER, notes TEXT
);
CREATE TABLE IF NOT EXISTS meta_kv (
  key TEXT PRIMARY KEY, value TEXT
);
CREATE TABLE IF NOT EXISTS snapshots (
  ts INTEGER PRIMARY KEY, data TEXT
);
"""


def connect(path=None):
    path = path or os.environ.get("NAVIGATOR_DB", "navigator.db")
    con = sqlite3.connect(path, timeout=15.0)
    con.execute("PRAGMA busy_timeout = 15000")
    con.executescript(SCHEMA)
    return con


def put_klines(con, venue, symbol, interval, rows):
    """rows: [(ts, o, h, l, c, v, qv, tbv)] — qv/tbv default to 0.0 if 6-tuples."""
    norm = []
    for r in rows:
        if len(r) == 6:
            norm.append((venue, symbol, interval, r[0], r[1], r[2], r[3], r[4], r[5], 0.0, 0.0))
        else:
            norm.append((venue, symbol, interval, r[0], r[1], r[2], r[3], r[4], r[5], r[6], r[7]))
    con.executemany(
        "INSERT OR REPLACE INTO klines VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        norm,
    )
    con.commit()
    return len(norm)


def get_klines(con, venue, symbol, interval, limit=None):
    """Returns [(ts, o, h, l, c, v, qv, tbv)] ascending by ts."""
    if limit:
        rows = con.execute(
            "SELECT ts,o,h,l,c,v,qv,tbv FROM klines "
            "WHERE venue=? AND symbol=? AND interval=? ORDER BY ts DESC LIMIT ?",
            (venue, symbol, interval, int(limit)),
        ).fetchall()
        rows.reverse()
        return rows
    return con.execute(
        "SELECT ts,o,h,l,c,v,qv,tbv FROM klines "
        "WHERE venue=? AND symbol=? AND interval=? ORDER BY ts ASC",
        (venue, symbol, interval),
    ).fetchall()


def put_funding_many(con, venue, symbol, rows):
    """rows: [(ts, rate_pct)] — upserts settled funding intervals."""
    con.executemany(
        "INSERT OR REPLACE INTO funding VALUES (?,?,?,?)",
        [(venue, symbol, ts, rate_pct) for ts, rate_pct in rows],
    )
    con.commit()
    return len(rows)


def put_oi_many(con, venue, symbol, rows):
    """rows: [(ts, oi_btc, oi_usd)]"""
    con.executemany(
        "INSERT OR REPLACE INTO open_interest VALUES (?,?,?,?,?)",
        [(venue, symbol, ts, oi_btc, oi_usd) for ts, oi_btc, oi_usd in rows],
    )
    con.commit()
    return len(rows)


def put_perp_taker(con, venue, symbol, interval, rows):
    """rows: [(ts, sell_btc, buy_btc)]"""
    con.executemany(
        "INSERT OR REPLACE INTO perp_taker VALUES (?,?,?,?,?,?)",
        [(venue, symbol, interval, ts, s, b) for ts, s, b in rows],
    )
    con.commit()
    return len(rows)


def get_perp_taker(con, venue, symbol, interval, limit=None):
    """Returns [(ts, sell_btc, buy_btc)] ascending by ts."""
    if limit:
        rows = con.execute(
            "SELECT ts, sell_btc, buy_btc FROM perp_taker "
            "WHERE venue=? AND symbol=? AND interval=? ORDER BY ts DESC LIMIT ?",
            (venue, symbol, interval, int(limit)),
        ).fetchall()
        rows.reverse()
        return rows
    return con.execute(
        "SELECT ts, sell_btc, buy_btc FROM perp_taker "
        "WHERE venue=? AND symbol=? AND interval=? ORDER BY ts ASC",
        (venue, symbol, interval),
    ).fetchall()


def put_macro(con, series_id, rows):
    """Upserts daily macro values so settled market closes and FRED revisions overwrite preliminary ticks."""
    con.executemany(
        "INSERT OR REPLACE INTO macro VALUES (?,?,?)",
        [(series_id, ts, v) for ts, v in rows],
    )
    con.commit()
    return len(rows)


def put_stablecoin_many(con, asset, rows):
    con.executemany(
        "INSERT OR REPLACE INTO stablecoin VALUES (?,?,?)",
        [(asset, ts, v) for ts, v in rows],
    )
    con.commit()
    return len(rows)


def put_onchain(con, metric, rows):
    con.executemany(
        "INSERT OR REPLACE INTO onchain VALUES (?,?,?)",
        [(metric, ts, v) for ts, v in rows],
    )
    con.commit()
    return len(rows)


def put_etf_flows(con, source, rows):
    """Upserts daily ETF netflow so late issuer filings overwrite partial intraday totals."""
    con.executemany(
        "INSERT OR REPLACE INTO etf_flows VALUES (?,?,?)",
        [(source, ts, v) for ts, v in rows],
    )
    con.commit()
    return len(rows)


def record_build(con, ts, status, pack_bytes, notes=""):
    con.execute("INSERT OR REPLACE INTO builds VALUES (?,?,?,?)", (ts, status, pack_bytes, notes))
    con.commit()


def get_pack_no(con):
    row = con.execute("SELECT value FROM meta_kv WHERE key='pack_no'").fetchone()
    return int(row[0]) if row else 0


def set_pack_no(con, n):
    con.execute("INSERT OR REPLACE INTO meta_kv VALUES ('pack_no', ?)", (str(int(n)),))
    con.commit()


def put_snapshot(con, ts, payload_dict):
    con.execute(
        "INSERT OR REPLACE INTO snapshots VALUES (?, ?)",
        (int(ts), json.dumps(payload_dict, separators=(",", ":"))),
    )
    con.commit()


def get_snapshots(con, since_ts=0):
    """Returns [(ts, dict)] ascending by ts."""
    rows = con.execute(
        "SELECT ts, data FROM snapshots WHERE ts >= ? ORDER BY ts ASC",
        (int(since_ts),),
    ).fetchall()
    out = []
    for ts, raw in rows:
        try:
            out.append((ts, json.loads(raw)))
        except Exception:
            continue
    return out


def prune_old(con, now_ts):
    """Keep navigator.db compact (<1 MB) across years of hourly runs and clean non-8h OKX / out-of-bounds Kote rows."""
    now_ts = int(now_ts)
    con.execute("DELETE FROM funding WHERE venue='okx' AND (ts % 28800) != 0")
    con.execute("DELETE FROM macro WHERE series_id='KoteBtcGoldZ52' AND (value < -15.0 OR value > 15.0)")
    con.execute("DELETE FROM klines WHERE interval='1H' AND ts < ?", (now_ts - 120 * 86400,))
    con.execute("DELETE FROM klines WHERE interval='4H' AND ts < ?", (now_ts - 400 * 86400,))
    con.execute("DELETE FROM klines WHERE interval='1Dutc' AND ts < ?", (now_ts - 2000 * 86400,))
    con.execute("DELETE FROM funding WHERE ts < ?", (now_ts - 200 * 86400,))
    con.execute("DELETE FROM open_interest WHERE ts < ?", (now_ts - 180 * 86400,))
    con.execute("DELETE FROM snapshots WHERE ts < ?", (now_ts - 60 * 86400,))
    con.execute(
        "DELETE FROM builds WHERE ts NOT IN (SELECT ts FROM builds ORDER BY ts DESC LIMIT 500)"
    )
    con.commit()


def series(con, table, key_col, key_val, value_col, order="ASC", limit=None):
    if limit and order.upper() == "ASC":
        # Fetch the NEWEST `limit` rows, then return in ascending order
        rows = con.execute(
            f"SELECT ts, {value_col} FROM {table} WHERE {key_col}=? ORDER BY ts DESC LIMIT ?",
            (key_val, int(limit)),
        ).fetchall()
        rows.reverse()
        return [(r[0], r[1]) for r in rows]
    q = f"SELECT ts, {value_col} FROM {table} WHERE {key_col}=? ORDER BY ts {order}"
    if limit:
        q += f" LIMIT {int(limit)}"
    return [(r[0], r[1]) for r in con.execute(q, (key_val,))]


def counts(con):
    tabs = (
        "klines",
        "funding",
        "open_interest",
        "perp_taker",
        "macro",
        "stablecoin",
        "onchain",
        "etf_flows",
        "snapshots",
    )
    return {t: con.execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in tabs}
