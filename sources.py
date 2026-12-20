"""BTC AI Navigator collectors — 100% self-reliant, pure stdlib, never raises.

Every collector returns a CollectResult with its own observation timestamp.
Closed UTC bars only for all klines; no forming candles enter indicators.
"""
import calendar
import json
import math
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

UA = {"User-Agent": "Mozilla/5.0 (BTC-AI-Navigator/1.0)"}
TIMEOUT = 25


@dataclass
class CollectResult:
    name: str
    ok: bool
    stamp: int = 0
    rows: int = 0
    note: str = ""
    extra: dict = field(default_factory=dict)


def _get(url, timeout=TIMEOUT):
    req = urllib.request.Request(url, headers=UA)
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))


def _ms(v):
    return int(int(v) / 1000)


# ---------------------------------------------------------------- 1. KLINES (closed UTC bars only)

def binance_vision_klines(con, interval_api, interval_store, limit=750):
    """Binance Vision global market-data mirror — works from US GitHub runners.
    Includes exact quote_vol and taker_buy_base_vol for exact VWAP and Spot CVD.
    """
    from store import put_klines
    try:
        # Paginate if limit > 1000 is ever requested; single call handles up to 1000
        url = (
            "https://data-api.binance.vision/api/v3/klines"
            f"?symbol=BTCUSDT&interval={interval_api}&limit={min(limit, 1000)}"
        )
        d = _get(url)
        now_ms = int(time.time() * 1000)
        rows = []
        for c in d:
            open_ms = int(c[0])
            close_ms = int(c[6])
            # Drop the currently forming bar strictly
            if close_ms > now_ms:
                continue
            rows.append((
                open_ms // 1000,
                float(c[1]),
                float(c[2]),
                float(c[3]),
                float(c[4]),
                float(c[5]),
                float(c[7]),   # quote_vol (USDT)
                float(c[9]),   # taker_buy_base_vol (BTC)
            ))
        if not rows:
            return CollectResult(f"binance-vision-{interval_store}", False, note="no closed bars")
        put_klines(con, "binance", "BTCUSDT", interval_store, rows)
        return CollectResult(
            f"binance-vision-{interval_store}",
            True,
            rows[-1][0],
            len(rows),
            extra={"venue": "binance", "symbol": "BTCUSDT", "last_close": rows[-1][4]},
        )
    except Exception as e:
        return CollectResult(f"binance-vision-{interval_store}", False, note=f"{type(e).__name__}: {e}")


def okx_klines(con, interval, limit=300):
    """OKX spot candles failover (confirmed bars only, c[8] == '1')."""
    from store import put_klines
    try:
        d = _get(f"https://www.okx.com/api/v5/market/candles?instId=BTC-USDT&bar={interval}&limit={min(limit, 300)}")
        if d.get("code") != "0":
            return CollectResult(f"okx-{interval}", False, note=f"okx code {d.get('code')}")
        rows = [
            (_ms(c[0]), float(c[1]), float(c[2]), float(c[3]), float(c[4]), float(c[5]), float(c[7]) if len(c) > 7 else 0.0, 0.0)
            for c in d["data"]
            if len(c) < 9 or str(c[8]) == "1"
        ][::-1]
        if not rows:
            return CollectResult(f"okx-{interval}", False, note="no closed bars")
        put_klines(con, "okx", "BTC-USDT", interval, rows)
        return CollectResult(
            f"okx-{interval}",
            True,
            rows[-1][0],
            len(rows),
            extra={"venue": "okx", "symbol": "BTC-USDT", "last_close": rows[-1][4]},
        )
    except Exception as e:
        return CollectResult(f"okx-{interval}", False, note=f"{type(e).__name__}: {e}")


def coinbase_klines(con, granularity, interval, limit=300):
    """Coinbase spot candles failover — drops forming candle strictly."""
    from store import put_klines
    try:
        d = _get(f"https://api.exchange.coinbase.com/products/BTC-USD/candles?granularity={granularity}")
        cutoff = int(time.time())
        rows = []
        for r in d:
            ts = int(r[0])
            if ts + int(granularity) > cutoff:
                continue
            rows.append((ts, float(r[3]), float(r[2]), float(r[1]), float(r[4]), float(r[5]), 0.0, 0.0))
        rows.sort()
        rows = rows[-limit:]
        if not rows:
            return CollectResult(f"coinbase-{interval}", False, note="no closed bars")
        put_klines(con, "coinbase", "BTC-USD", interval, rows)
        return CollectResult(
            f"coinbase-{interval}",
            True,
            rows[-1][0],
            len(rows),
            extra={"venue": "coinbase", "symbol": "BTC-USD", "last_close": rows[-1][4]},
        )
    except Exception as e:
        return CollectResult(f"coinbase-{interval}", False, note=f"{type(e).__name__}: {e}")


def klines_with_failover(con, interval):
    """Binance Vision primary (exact taker_buy_vol + quote_vol), OKX/Coinbase failover."""
    plan = {
        "1Dutc": [
            ("binance", lambda: binance_vision_klines(con, "1d", "1Dutc", 450)),
            ("okx", lambda: okx_klines(con, "1Dutc", 300)),
            ("coinbase", lambda: coinbase_klines(con, 86400, "1Dutc", 300)),
        ],
        "4H": [
            ("binance", lambda: binance_vision_klines(con, "4h", "4H", 300)),
            ("okx", lambda: okx_klines(con, "4H", 300)),
        ],
        "1H": [
            ("binance", lambda: binance_vision_klines(con, "1h", "1H", 750)),
            ("okx", lambda: okx_klines(con, "1H", 300)),
            ("coinbase", lambda: coinbase_klines(con, 3600, "1H", 300)),
        ],
    }[interval]
    tried = []
    for venue, fn in plan:
        r = fn()
        if r.ok:
            return r
        tried.append(f"{venue}: {r.note[:40]}")
    return CollectResult(f"klines-{interval}", False, note="; ".join(tried))


# ---------------------------------------------------------------- 2. LIVE SPOT + L2 ORDER BOOKS

def live_spot_venues(con):
    """Same-session spot tickers across Coinbase, Kraken, OKX, and Binance Vision."""
    venues = {}
    notes = []
    ts_now = int(time.time())

    for name, fn in [
        ("coinbase", lambda: float(_get("https://api.exchange.coinbase.com/products/BTC-USD/ticker")["price"])),
        ("kraken", lambda: float(next(iter(_get("https://api.kraken.com/0/public/Ticker?pair=XBTUSD")["result"].values()))["c"][0])),
        ("okx", lambda: float(_get("https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT")["data"][0]["last"])),
        ("binance", lambda: float(_get("https://data-api.binance.vision/api/v3/ticker/price?symbol=BTCUSDT")["price"])),
    ]:
        try:
            venues[name] = fn()
        except Exception as e:
            notes.append(f"{name}: {type(e).__name__}")

    return CollectResult(
        "live-spot",
        len(venues) >= 2,
        ts_now if venues else 0,
        len(venues),
        note="; ".join(notes),
        extra={"prices": venues, "ts": ts_now},
    )


def _book_metrics(bids, asks):
    """bids/asks: list of (price, qty_btc). Returns mid, bands (+-0.5/1/2%), and largest walls within +-3%."""
    if not bids or not asks:
        return None
    bids = sorted(bids, key=lambda x: -x[0])
    asks = sorted(asks, key=lambda x: x[0])
    best_bid, best_ask = bids[0][0], asks[0][0]
    if best_bid <= 0 or best_ask <= 0:
        return None
    mid = (best_bid + best_ask) / 2.0
    bands = {}
    for pct in (0.5, 1.0, 2.0):
        lo = mid * (1.0 - pct / 100.0)
        hi = mid * (1.0 + pct / 100.0)
        b_btc = sum(q for p, q in bids if p >= lo)
        a_btc = sum(q for p, q in asks if p <= hi)
        bands[pct] = {"bid_btc": b_btc, "ask_btc": a_btc}
    # Largest single resting price level within +-3%
    near_bids = [(p, q) for p, q in bids if p >= mid * 0.97]
    near_asks = [(p, q) for p, q in asks if p <= mid * 1.03]
    top_bid = max(near_bids, key=lambda x: x[1]) if near_bids else None
    top_ask = max(near_asks, key=lambda x: x[1]) if near_asks else None
    return {"mid": mid, "bands": bands, "top_bid": top_bid, "top_ask": top_ask}


def order_books(con):
    """Live L2 REST order-book snapshots (visible resting liquidity only, NOT liquidation estimates)."""
    ts_now = int(time.time())
    per_venue = {}
    notes = []

    # Coinbase L2
    try:
        d = _get("https://api.exchange.coinbase.com/products/BTC-USD/book?level=2")
        bids = [(float(x[0]), float(x[1])) for x in d.get("bids", [])]
        asks = [(float(x[0]), float(x[1])) for x in d.get("asks", [])]
        m = _book_metrics(bids, asks)
        if m:
            per_venue["coinbase"] = m
    except Exception as e:
        notes.append(f"coinbase: {type(e).__name__}")

    # OKX L2 (books-full up to 5000 levels so +-2% depth & +-3% walls are fully covered; fallback to books?sz=400)
    okx_endpoint = None
    try:
        row = None
        for ep_name, okx_url in (
            ("books-full", "https://www.okx.com/api/v5/market/books-full?instId=BTC-USDT&sz=5000"),
            ("books", "https://www.okx.com/api/v5/market/books?instId=BTC-USDT&sz=400"),
        ):
            try:
                d = _get(okx_url)
                cand = (d.get("data") or [{}])[0]
                if cand.get("bids") and cand.get("asks"):
                    row = cand
                    okx_endpoint = ep_name
                    break
            except Exception:
                continue
        if row:
            bids = [(float(x[0]), float(x[1])) for x in row.get("bids", [])]
            asks = [(float(x[0]), float(x[1])) for x in row.get("asks", [])]
            m = _book_metrics(bids, asks)
            if m:
                per_venue["okx"] = m
        else:
            notes.append("okx: empty")
    except Exception as e:
        notes.append(f"okx: {type(e).__name__}")

    # Kraken Depth (top 500 levels)
    try:
        d = _get("https://api.kraken.com/0/public/Depth?pair=XBTUSD&count=500")
        res = next(iter((d.get("result") or {}).values()))
        bids = [(float(x[0]), float(x[1])) for x in res.get("bids", [])]
        asks = [(float(x[0]), float(x[1])) for x in res.get("asks", [])]
        m = _book_metrics(bids, asks)
        if m:
            per_venue["kraken"] = m
    except Exception as e:
        notes.append(f"kraken: {type(e).__name__}")

    if not per_venue:
        return CollectResult("order-books", False, note="; ".join(notes))

    # Aggregate across all responding venues
    agg_bands = {}
    for pct in (0.5, 1.0, 2.0):
        b_tot = sum(v["bands"][pct]["bid_btc"] for v in per_venue.values())
        a_tot = sum(v["bands"][pct]["ask_btc"] for v in per_venue.values())
        imb = ((b_tot - a_tot) / (b_tot + a_tot) * 100.0) if (b_tot + a_tot) > 0 else 0.0
        agg_bands[pct] = {"bid_btc": b_tot, "ask_btc": a_tot, "imb_pct": imb}

    best_bid_wall = None
    best_ask_wall = None
    for vname, vdata in per_venue.items():
        if vdata["top_bid"] and (best_bid_wall is None or vdata["top_bid"][1] > best_bid_wall[1]):
            best_bid_wall = (vdata["top_bid"][0], vdata["top_bid"][1], vname)
        if vdata["top_ask"] and (best_ask_wall is None or vdata["top_ask"][1] > best_ask_wall[1]):
            best_ask_wall = (vdata["top_ask"][0], vdata["top_ask"][1], vname)

    return CollectResult(
        "order-books",
        True,
        ts_now,
        len(per_venue),
        note="; ".join(notes),
        extra={
            "venues": list(per_venue.keys()),
            "okx_endpoint_used": okx_endpoint,
            "bands": agg_bands,
            "top_bid_wall": best_bid_wall,
            "top_ask_wall": best_ask_wall,
        },
    )


# ---------------------------------------------------------------- 3. DERIVATIVES (OKX + Deribit + CMC)

def _filter_closed_okx_perp_taker(raw_rows, now_s):
    """Filter OKX 1D perp taker rows to strictly closed 24h bars (OKX 1D bars start at 16:00 UTC / 00:00 UTC+8)."""
    out = []
    for r in reversed(raw_rows or []):
        ts_s = _ms(r[0])
        if ts_s + 86400 > now_s:
            continue
        out.append((ts_s, float(r[1]), float(r[2])))
    return out


def _filter_closed_okx_4h_oi(raw_rows, now_s):
    """Filter OKX 4H OI history to strictly closed 4h bars (ts + 14400 <= now_s), oldest -> newest."""
    out = []
    for r in reversed(raw_rows or []):
        ts_s = _ms(r[0])
        if ts_s + 14400 > now_s:
            continue
        out.append((ts_s, float(r[2]), float(r[3])))
    return out


def okx_derivs(con):
    """OKX funding (+100 historical 8h samples), OI (+4H history), perp basis, perp taker flow, top-trader L/S."""
    from store import put_funding_many, put_oi_many, put_perp_taker
    extra = {}
    notes = []
    stamp = 0
    now_s = int(time.time())

    # Current funding (live) + up to 300 settled 8h funding intervals (~100 days!)
    try:
        f_cur = _get("https://www.okx.com/api/v5/public/funding-rate?instId=BTC-USDT-SWAP")["data"][0]
        fr_cur = float(f_cur["fundingRate"]) * 100.0
        fts = min(_ms(f_cur.get("ts") or now_s * 1000), now_s)

        existing_n = con.execute("SELECT COUNT(*) FROM funding WHERE venue='okx' AND (ts % 28800)=0").fetchone()[0]
        pages = 3 if existing_n < 270 else 1
        f_rows = []
        after_ms = None
        for _ in range(pages):
            url = "https://www.okx.com/api/v5/public/funding-rate-history?instId=BTC-USDT-SWAP&limit=100"
            if after_ms:
                url += f"&after={after_ms}"
            batch = _get(url).get("data") or []
            if not batch:
                break
            for r in batch:
                ts_settled = _ms(r["fundingTime"])
                if ts_settled <= now_s and (ts_settled % 28800) == 0:
                    f_rows.append((ts_settled, float(r["fundingRate"]) * 100.0))
            oldest = min(int(r["fundingTime"]) for r in batch)
            if oldest == after_ms:
                break
            after_ms = oldest

        if f_rows:
            put_funding_many(con, "okx", "BTC-USDT-SWAP", f_rows)
        extra["funding_pct"] = fr_cur
        stamp = max(stamp, fts)
    except Exception as e:
        notes.append(f"funding: {type(e).__name__}")

    # Current OI + perp/spot basis
    try:
        o_cur = _get("https://www.okx.com/api/v5/public/open-interest?instId=BTC-USDT-SWAP")["data"][0]
        oi_btc = float(o_cur.get("oiCcy") or 0.0)
        ots = min(_ms(o_cur.get("ts") or now_s * 1000), now_s)
        perp_px = float(_get("https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT-SWAP")["data"][0]["last"])
        spot_px = float(_get("https://www.okx.com/api/v5/market/ticker?instId=BTC-USDT")["data"][0]["last"])
        put_oi_many(con, "okx", "BTC-USDT-SWAP", [(ots, oi_btc, oi_btc * perp_px)])
        extra["oi_btc"] = oi_btc
        extra["oi_usd"] = oi_btc * perp_px
        extra["perp_px"] = perp_px
        extra["basis_pct"] = (perp_px / spot_px - 1.0) * 100.0
        stamp = max(stamp, ots)
    except Exception as e:
        notes.append(f"oi-cur: {type(e).__name__}")

    # 4H OI history (strictly closed 4h bars for 4H & 24H OI delta)
    try:
        oh = _get("https://www.okx.com/api/v5/rubik/stat/contracts/open-interest-history?instId=BTC-USDT-SWAP&period=4H&limit=30")["data"]
        # [ts_ms, oi_contracts, oi_btc, oi_usd], newest first; drop any bar whose 4h window has not closed yet
        oh_rows = _filter_closed_okx_4h_oi(oh, now_s)
        con.execute(
            "DELETE FROM open_interest WHERE venue='okx' AND symbol='BTC-USDT-SWAP-4H' AND ts + 14400 > ?",
            (now_s,),
        )
        con.commit()
        if oh_rows:
            put_oi_many(con, "okx", "BTC-USDT-SWAP-4H", oh_rows)
        if len(oh_rows) >= 2:
            extra["oi_4h_delta_btc"] = oh_rows[-1][1] - oh_rows[-2][1]
            extra["oi_4h_delta_pct"] = (oh_rows[-1][1] / oh_rows[-2][1] - 1.0) * 100.0 if oh_rows[-2][1] else None
        if len(oh_rows) >= 7:
            extra["oi_24h_delta_btc"] = oh_rows[-1][1] - oh_rows[-7][1]
            extra["oi_24h_delta_pct"] = (oh_rows[-1][1] / oh_rows[-7][1] - 1.0) * 100.0 if oh_rows[-7][1] else None
    except Exception as e:
        notes.append(f"oi-hist: {type(e).__name__}")

    # Perp taker volume (1D, unit=0 -> BTC) -> Perp CVD 7D / 30D
    try:
        tv = _get("https://www.okx.com/api/v5/rubik/stat/taker-volume-contract?instId=BTC-USDT-SWAP&period=1D&unit=0&limit=35")["data"]
        # [ts_ms, sell_btc, buy_btc], newest first; drop any bar whose 24h window has not closed yet
        tv_rows = _filter_closed_okx_perp_taker(tv, now_s)
        con.execute(
            "DELETE FROM perp_taker WHERE venue='okx' AND symbol='BTC-USDT-SWAP' AND interval='1D' AND ts + 86400 > ?",
            (now_s,),
        )
        con.commit()
        if tv_rows:
            put_perp_taker(con, "okx", "BTC-USDT-SWAP", "1D", tv_rows)
    except Exception as e:
        notes.append(f"perp-taker: {type(e).__name__}")

    # Top-trader long/short account ratio (4H)
    try:
        ls = _get("https://www.okx.com/api/v5/rubik/stat/contracts/long-short-account-ratio-contract-top-trader?instId=BTC-USDT-SWAP&period=4H&limit=5")["data"]
        if ls:
            ratio = float(ls[0][1])
            extra["top_ls_ratio"] = ratio
            extra["top_long_pct"] = (ratio / (1.0 + ratio)) * 100.0
    except Exception as e:
        notes.append(f"top-ls: {type(e).__name__}")

    return CollectResult("okx-derivs", bool(extra), stamp or now_s, len(extra), note="; ".join(notes), extra=extra)


def deribit_derivs(con):
    """Deribit perpetual funding/OI + options ATM IV, wing spread, total OI, and DVOL (with 240D percentile)."""
    from store import put_funding_many, put_oi_many
    extra = {}
    notes = []
    now_s = int(time.time())

    # Perpetual funding + OI (second independent funding/OI venue!)
    try:
        dp = _get("https://www.deribit.com/api/v2/public/ticker?instrument_name=BTC-PERPETUAL")["result"]
        fr8 = float(dp["funding_8h"]) * 100.0
        idx_px = float(dp["index_price"])
        last_px = float(dp["last_price"])
        oi_usd = float(dp["open_interest"])
        oi_btc = oi_usd / idx_px if idx_px > 0 else 0.0
        ts_s = min(_ms(dp.get("timestamp") or now_s * 1000), now_s)
        put_funding_many(con, "deribit", "BTC-PERPETUAL", [(ts_s, fr8)])
        put_oi_many(con, "deribit", "BTC-PERPETUAL", [(ts_s, oi_btc, oi_usd)])
        extra["perp_funding_8h_pct"] = fr8
        extra["perp_oi_usd"] = oi_usd
        extra["perp_oi_btc"] = oi_btc
        extra["perp_basis_pct"] = (last_px / idx_px - 1.0) * 100.0 if idx_px > 0 else None
    except Exception as e:
        notes.append(f"perp: {type(e).__name__}")

    # Options summary (ATM IV, 0.75x put - 1.25x call wing spread, full option OI across all strikes)
    try:
        idx = _get("https://www.deribit.com/api/v2/public/get_index_price?index_name=btc_usd")
        spot = float(idx["result"]["index_price"])
        bs = _get("https://www.deribit.com/api/v2/public/get_book_summary_by_currency?currency=BTC&kind=option")
        all_opt = bs.get("result") or []

        # Aggregate OI across ALL option instruments first (including deep ITM/OTM rows without mark_iv)
        total_oi_contracts = 0.0
        oi_by_exp = {}
        for r in all_opt:
            parts = str(r.get("instrument_name", "")).split("-")
            if len(parts) < 4:
                continue
            oi_c = float(r.get("open_interest") or 0.0)
            total_oi_contracts += oi_c
            oi_by_exp[parts[1]] = oi_by_exp.get(parts[1], 0.0) + oi_c

        rows = []
        for r in all_opt:
            if not r.get("mark_iv"):
                continue
            parts = str(r.get("instrument_name", "")).split("-")
            try:
                strike = float(parts[2])
            except (IndexError, ValueError):
                continue
            r2 = dict(r)
            r2["strike"] = strike
            rows.append(r2)
        if rows:
            # Sort expiries chronologically by actual date rather than lexicographically
            def _exp_key(exp_s):
                try:
                    return time.strptime(exp_s, "%d%b%y")
                except ValueError:
                    return time.strptime("31DEC99", "%d%b%y")
            expiries = sorted({r["instrument_name"].split("-")[1] for r in rows}, key=_exp_key)
            # Choose nearest expiry with at least 7 days to keep wing IV spread comparable day-to-day
            near = expiries[-1]
            near_dte = None
            for ex in expiries:
                try:
                    # Deribit options expire at 08:00 UTC on expiry date
                    ex_ts = calendar.timegm(time.strptime(ex, "%d%b%y")) + 8 * 3600
                    dte_val = (ex_ts - now_s) / 86400.0
                    if dte_val >= 7.0:
                        near = ex
                        near_dte = round(dte_val, 1)
                        break
                except ValueError:
                    continue
            import compute as _C
            near_rows = [r for r in rows if r["instrument_name"].split("-")[1] == near]
            atm = min(near_rows, key=lambda r: abs(r["strike"] - spot))
            atm_iv = float(atm["mark_iv"])
            extra["atm_iv"] = atm_iv
            put_target, call_target = _C.bs_25d_strikes(spot, atm_iv, near_dte)
            skew_method = "approx_25d_bs"
            if put_target is None or call_target is None:
                put_target, call_target = spot * 0.85, spot * 1.15
                skew_method = "fixed_15pct_fallback"
            puts_pool = [r for r in near_rows if r["instrument_name"].endswith("P") and (r.get("open_interest") or 0) > 0]
            if not puts_pool:
                puts_pool = [r for r in near_rows if r["instrument_name"].endswith("P")]
            calls_pool = [r for r in near_rows if r["instrument_name"].endswith("C") and (r.get("open_interest") or 0) > 0]
            if not calls_pool:
                calls_pool = [r for r in near_rows if r["instrument_name"].endswith("C")]
            if puts_pool and calls_pool:
                put_w = min(puts_pool, key=lambda r: abs(r["strike"] - put_target))
                call_w = min(calls_pool, key=lambda r: abs(r["strike"] - call_target))
                extra["wing_skew"] = float(put_w["mark_iv"]) - float(call_w["mark_iv"])
                extra["skew_method"] = skew_method
                extra["skew_put_strike"] = float(put_w["strike"])
                extra["skew_put_iv"] = float(put_w["mark_iv"])
                extra["skew_put_oi"] = float(put_w.get("open_interest") or 0.0)
                extra["skew_call_strike"] = float(call_w["strike"])
                extra["skew_call_iv"] = float(call_w["mark_iv"])
                extra["skew_call_oi"] = float(call_w.get("open_interest") or 0.0)
            extra["oi_contracts"] = total_oi_contracts
            extra["expiry"] = near
            if near_dte is not None:
                extra["dte"] = near_dte

            # Top 3 upcoming expiries within 14.5 days by OI, displayed in chronological DTE order
            all_expiries = sorted(oi_by_exp.keys(), key=_exp_key)
            upcoming = []
            for ex in all_expiries:
                try:
                    ex_ts = calendar.timegm(time.strptime(ex, "%d%b%y")) + 8 * 3600
                    dte_v = (ex_ts - now_s) / 86400.0
                    if 0.0 < dte_v <= 14.5:
                        upcoming.append((ex, round(dte_v, 1), round(oi_by_exp.get(ex, 0.0))))
                except ValueError:
                    continue
            upcoming.sort(key=lambda x: -x[2])
            extra["upcoming_expiries"] = sorted(upcoming[:3], key=lambda x: x[1])
            if oi_by_exp:
                top_ex = max(oi_by_exp, key=lambda k: oi_by_exp[k])
                try:
                    top_dte = round((calendar.timegm(time.strptime(top_ex, "%d%b%y")) + 8 * 3600 - now_s) / 86400.0, 1)
                except ValueError:
                    top_dte = None
                extra["largest_expiry"] = (top_ex, top_dte, round(oi_by_exp[top_ex]))
    except Exception as e:
        notes.append(f"options: {type(e).__name__}")

    # DVOL current + 240D daily percentile
    try:
        now_ms = now_s * 1000
        start_ms = (now_s - 250 * 86400) * 1000
        dv = _get(
            "https://www.deribit.com/api/v2/public/get_volatility_index_data"
            f"?currency=BTC&start_timestamp={start_ms}&end_timestamp={now_ms}&resolution=1D"
        )["result"]["data"]
        vals = [float(r[4]) for r in dv if len(r) >= 5]
        if vals:
            cur = vals[-1]
            extra["dvol"] = cur
            if len(vals) >= 30:
                extra["dvol_pct_240d"] = 100.0 * sum(1 for x in vals if x <= cur) / len(vals)
                extra["dvol_n"] = len(vals)
    except Exception as e:
        notes.append(f"dvol: {type(e).__name__}")

    return CollectResult("deribit-derivs", bool(extra), now_s, len(extra), note="; ".join(notes), extra=extra)


def _parse_cmc_funding_avg_pct(payload):
    """Parse CMC market-wide 8h average funding rate in percent from current or legacy schema."""
    data = (payload or {}).get("data") or {}
    val = None
    if data.get("avgFundingRate") is not None:
        # CMC v3 overall endpoint returns a decimal rate (e.g. 0.00001404 -> 0.001404%)
        val = float(data["avgFundingRate"]) * 100.0
    elif (data.get("current") or {}).get("value") is not None:
        val = float(data["current"]["value"])
    if val is not None and -1.0 <= val <= 1.0:
        return val
    return None


def cmc_derivs_and_etf(con):
    """CoinMarketCap public endpoints: US Spot BTC ETF netflow (1D/5D/20D), estimated 24h liquidations & map levels."""
    from store import put_etf_flows
    extra = {}
    notes = []
    now_s = int(time.time())
    etf_stamp = 0

    # US Spot BTC ETF Netflow (chart has ~21 trading days)
    try:
        ch = _get("https://api.coinmarketcap.com/data-api/v3/etf/overview/netflow/chart?category=btc&range=30d&convertId=2781")
        pts = (ch.get("data") or {}).get("points") or []
        etf_rows = []
        for p in pts:
            v = p.get("btcValue") if p.get("btcValue") is not None else p.get("value")
            if v is None or not p.get("timestamp"):
                continue
            fv = float(v)
            if abs(fv) <= 1e-6:  # skip US market-holiday $0 placeholders so windows count trading days only
                continue
            ts_s = _ms(p["timestamp"]) if int(p["timestamp"]) > 1e11 else int(p["timestamp"])
            etf_rows.append((ts_s, fv))
        etf_rows.sort()
        if etf_rows:
            put_etf_flows(con, "cmc", etf_rows)
            etf_stamp = etf_rows[-1][0]
            extra["etf_stamp"] = etf_stamp
            extra["etf_1d"] = etf_rows[-1][1]
            if len(etf_rows) >= 5:
                extra["etf_5d"] = sum(v for _, v in etf_rows[-5:])
            if len(etf_rows) >= 20:
                extra["etf_20d"] = sum(v for _, v in etf_rows[-20:])
    except Exception as e:
        notes.append(f"etf: {type(e).__name__}")

    # Market-wide average funding rate
    try:
        fr = _get("https://api.coinmarketcap.com/data-api/v3/cryptocurrency/funding-rate/overall?marketCapRange.min=50000000")
        cur_pct = _parse_cmc_funding_avg_pct(fr)
        if cur_pct is not None:
            extra["cmc_funding_avg_pct"] = cur_pct
    except Exception as e:
        notes.append(f"funding-avg: {type(e).__name__}")

    # Estimated 24h liquidations summary
    try:
        ls = _get("https://api.coinmarketcap.com/data-api/v3/liquidations/summary?symbol=BTC").get("data") or {}
        if ls.get("total") is not None:
            extra["liq_total"] = float(ls["total"])
            extra["liq_longs"] = float(ls.get("longs") or 0.0)
            extra["liq_shorts"] = float(ls.get("shorts") or 0.0)
            extra["liq_chg_24h"] = float(ls.get("totalChange24h") or 0.0)
    except Exception as e:
        notes.append(f"liq-summary: {type(e).__name__}")

    # Estimated liquidation map key levels (24h & 7d) — strictly labeled ESTIMATED
    for rng, key in [("24h", "liq_map_24h"), ("7d", "liq_map_7d")]:
        try:
            lm = _get(
                "https://api.coinmarketcap.com/data-api/v3/liquidations/map/history"
                f"?exchangeId=8112&baseId=1&scope=token&convertId=2781&range={rng}"
            )
            cards = ((lm.get("data") or {}).get("cards") or {})
            if rng == "24h":
                kl = cards.get("keyLevels") or {}
                ab = cards.get("liquidityAboveBelow") or {}
                extra["liq_est_above_24h"] = float((kl.get("shorts") or {}).get("level")) if (kl.get("shorts") or {}).get("level") else None
                extra["liq_est_below_24h"] = float((kl.get("longs") or {}).get("level")) if (kl.get("longs") or {}).get("level") else None
                a_v = float(ab.get("above") or 0.0)
                b_v = float(ab.get("below") or 0.0)
                if a_v + b_v > 0:
                    extra["liq_est_above_share_pct"] = a_v / (a_v + b_v) * 100.0
            else:
                mag = (cards.get("largestMagnetZone") or {}).get("level")
                extra["liq_est_magnet_7d"] = float(mag) if mag else None
        except Exception as e:
            notes.append(f"{key}: {type(e).__name__}")

    return CollectResult("cmc", bool(extra), now_s, len(extra), note="; ".join(notes), extra=extra)


# ---------------------------------------------------------------- 4. ON-CHAIN (CoinMetrics)

CM_METRICS = ["CapMVRVCur", "CapMrktCurUSD", "PriceUSD", "AdrActCnt", "IssTotUSD"]


def coinmetrics(con, days=400):
    from store import put_onchain
    try:
        url = (
            "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
            f"?assets=btc&metrics={','.join(CM_METRICS)}&frequency=1d&page_size={days}&sort=time"
        )
        d = _get(url)
        batch = d.get("data", [])
        counts, stamp = {}, 0
        for row in batch:
            ts = calendar.timegm(time.strptime(row["time"][:10], "%Y-%m-%d"))
            for m in CM_METRICS:
                if row.get(m) not in (None, ""):
                    put_onchain(con, m, [(ts, float(row[m]))])
                    counts[m] = counts.get(m, 0) + 1
                    stamp = max(stamp, ts)
        return CollectResult("coinmetrics", bool(counts), stamp, sum(counts.values()), extra={"counts": counts})
    except Exception as e:
        return CollectResult("coinmetrics", False, note=f"{type(e).__name__}: {e}")


ALGOROS_SOPR_URLS = {
    "sopr": ("AlgorosSOPR", "https://algoros.ai/metrics/sopr", 0.1, 10.0),
    "asopr": ("AlgorosASOPR", "https://algoros.ai/metrics/asopr", 0.1, 10.0),
    "sth_sopr": ("AlgorosSTHSOPR", "https://algoros.ai/metrics/sth-sopr", 0.1, 10.0),
    "lth_sopr": ("AlgorosLTHSOPR", "https://algoros.ai/metrics/lth-sopr", 0.1, 10.0),
    "sth_realized_price": ("AlgorosSTHRealizedPrice", "https://algoros.ai/metrics/sth-realized-price", 1000.0, 1000000.0),
    "mvrv_z_score": ("AlgorosMVRVZ", "https://algoros.ai/metrics/mvrv-z-score", -5.0, 20.0),
}


def _parse_algoros_page(html, now_s=None, min_val=0.1, max_val=10.0):
    """Parse (value, utc_ts) from an Algoros SSR metric page, returning (None, None) if invalid."""
    if not html:
        return None, None
    now_s = int(now_s if now_s is not None else time.time())
    m_val = re.search(
        r'<span class="label"[^>]*>Today</span>\s*<span class="mono value"[^>]*>([^<]+)</span>',
        html,
    )
    m_ts = re.search(r"As of (\d{2}/\d{2}/\d{4}),\s*(\d{2}:\d{2})\s*UTC", html)
    if not (m_val and m_ts):
        return None, None
    try:
        raw = m_val.group(1).strip().replace("$", "").replace(",", "").replace("\u2212", "-")
        val = float(raw)
        if not (min_val <= val <= max_val):
            return None, None
        dt = datetime.strptime(f"{m_ts.group(1)} {m_ts.group(2)}", "%m/%d/%Y %H:%M").replace(tzinfo=timezone.utc)
        ts = int(dt.timestamp())
        if ts > now_s + 300:
            return None, None
        return val, ts
    except (ValueError, OverflowError):
        return None, None


def algoros_sopr(con):
    """Algoros own-node daily single-ledger on-chain suite (SOPR, STH cost basis, MVRV-Z; graceful None on layout change/block)."""
    from store import put_onchain
    now_s = int(time.time())
    extra = {}
    notes = []
    stamp = 0
    for field_name, (db_metric, url, min_v, max_v) in ALGOROS_SOPR_URLS.items():
        try:
            req = urllib.request.Request(
                url,
                headers={"User-Agent": "Mozilla/5.0 (compatible; BTC-AI-Navigator/1.1)"},
            )
            with urllib.request.urlopen(req, timeout=TIMEOUT) as r:
                html = r.read().decode("utf-8", "replace")
            val, ts = _parse_algoros_page(html, now_s=now_s, min_val=min_v, max_val=max_v)
            if val is not None and ts is not None:
                day_ts = (ts // 86400) * 86400
                put_onchain(con, db_metric, [(day_ts, val)])
                extra[field_name] = val
                stamp = max(stamp, ts)
            else:
                notes.append(f"{field_name}: parse")
        except Exception as e:
            notes.append(f"{field_name}: {type(e).__name__}")
    if stamp:
        extra["as_of_ts"] = stamp
    found = sum(1 for k in ALGOROS_SOPR_URLS if k in extra)
    return CollectResult("algoros-sopr", found > 0, stamp, found, note="; ".join(notes), extra=extra)


# ---------------------------------------------------------------- 5. STABLECOINS (DefiLlama full history)

def defillama_stablecoins(con):
    """Full daily peggedUSD stablecoin history -> instant 7D and 30D changes on Day 1."""
    from store import put_stablecoin_many
    try:
        d = _get("https://stablecoins.llama.fi/stablecoincharts/all", timeout=30)
        rows = []
        now_s = int(time.time())
        for item in d[-120:]:
            ts = int(item["date"])
            if ts > now_s:
                continue
            val = (item.get("totalCirculating") or {}).get("peggedUSD")
            if isinstance(val, (int, float)) and val > 0:
                rows.append((ts, float(val)))
        rows.sort()
        if not rows:
            return CollectResult("defillama", False, note="no peggedUSD rows parsed")
        put_stablecoin_many(con, "peggedUSD", rows)
        return CollectResult("defillama", True, rows[-1][0], len(rows), extra={"supply_usd": rows[-1][1]})
    except Exception as e:
        return CollectResult("defillama", False, note=f"{type(e).__name__}: {e}")


# ---------------------------------------------------------------- 6. MACRO (Yahoo same-day + FRED real yield)

YAHOO_MACRO = {
    "YF_TNX": ("%5ETNX", "US 10Y yield %"),
    "YF_DXY": ("DX-Y.NYB", "US Dollar Index (DXY)"),
    "YF_VIX": ("%5EVIX", "VIX"),
    "YF_SPX": ("%5EGSPC", "S&P 500"),
    "YF_GOLD": ("GC%3DF", "Gold futures USD/oz"),
}


def yahoo_macro(con):
    """Same-day / latest market-session daily series for 10Y yield, DXY, VIX, S&P 500, and Gold."""
    from store import put_macro
    got, fails, stamp = 0, [], 0
    latest_meta = {}
    for sid, (ticker, _label) in YAHOO_MACRO.items():
        try:
            rng = "2y" if sid == "YF_GOLD" else "4mo"
            url = f"https://query1.finance.yahoo.com/v8/finance/chart/{ticker}?range={rng}&interval=1d"
            d = _get(url)
            res = d["chart"]["result"][0]
            ts_list = res.get("timestamp") or []
            closes = (res.get("indicators", {}).get("quote") or [{}])[0].get("close") or []
            rows = []
            for t, c in zip(ts_list, closes):
                if t is None or c is None:
                    continue
                # Normalize each trading-day bar to UTC date midnight for clean alignment
                day_ts = (int(t) // 86400) * 86400
                rows.append((day_ts, float(c)))
            # Keep last entry per UTC day
            dedup = {}
            for dt_s, v in rows:
                dedup[dt_s] = v
            clean = sorted(dedup.items())
            if clean:
                put_macro(con, sid, clean)
                got += 1
                meta_obj = res.get("meta") or {}
                meta_t = int(meta_obj.get("regularMarketTime") or clean[-1][0])
                reg_period = ((meta_obj.get("currentTradingPeriod") or {}).get("regular") or {})
                reg_start = int(reg_period.get("start") or 0)
                reg_end = int(reg_period.get("end") or 0)
                now_yf = int(time.time())
                provisional = bool(reg_start and reg_end and reg_start <= now_yf < reg_end and reg_start <= meta_t <= reg_end)
                stamp = max(stamp, min(meta_t, now_yf))
                latest_meta[sid] = {
                    "ts": meta_t,
                    "val": clean[-1][1],
                    "provisional": provisional,
                    "last_day_ts": int(clean[-1][0]),
                }
            else:
                fails.append(f"{sid}: empty")
        except Exception as e:
            fails.append(f"{sid}: {type(e).__name__}")
    return CollectResult("yahoo-macro", got > 0, stamp, got, note="; ".join(fails), extra=latest_meta)


FRED_SERIES = {
    "DFII10": "US 10Y real yield %",
    "DGS10": "US 10Y yield % (FRED)",
    "DTWEXBGS": "Broad dollar index (FRED)",
    "VIXCLS": "VIX (FRED)",
    "SP500": "S&P 500 (FRED)",
}


def fred_macro(con):
    """Official FRED API (requires free FRED_API_KEY secret) for US 10Y Real Yield + backup macro."""
    from store import put_macro
    key = os.environ.get("FRED_API_KEY", "").strip()
    if not key:
        return CollectResult("fred", False, note="no FRED_API_KEY set — US 10Y real yield unavailable")
    got, fails, stamp = 0, [], 0
    for sid in FRED_SERIES:
        try:
            url = (
                f"https://api.stlouisfed.org/fred/series/observations?series_id={sid}"
                f"&api_key={key}&file_type=json&sort_order=desc&limit=90"
            )
            d = _get(url)
            rows = []
            for o in d.get("observations", []):
                if o["value"] in (".", ""):
                    continue
                ts = calendar.timegm(time.strptime(o["date"], "%Y-%m-%d"))
                rows.append((ts, float(o["value"])))
            if rows:
                rows.sort()
                put_macro(con, sid, rows)
                got += 1
                stamp = max(stamp, rows[-1][0])
            else:
                fails.append(f"{sid}: empty")
        except Exception as e:
            fails.append(f"{sid}: {type(e).__name__}")
    return CollectResult("fred", got > 0, stamp, got, note="; ".join(fails))


# ---------------------------------------------------------------- 7. USD MACRO CALENDAR

FF_CALENDAR_URLS = (
    "https://nfs.faireconomy.media/ff_calendar_thisweek.json",
    "https://nfs.faireconomy.media/ff_calendar_nextweek.json",
)


def _parse_ff_calendar_events(raw_items):
    """Parse USD High/Medium impact macro events from ForexFactory JSON feed."""
    if not isinstance(raw_items, list):
        return []
    seen = set()
    events = []
    for item in raw_items:
        if not isinstance(item, dict):
            continue
        if (item.get("country") or "").upper() != "USD":
            continue
        impact = (item.get("impact") or "").strip().title()
        if impact not in ("High", "Medium"):
            continue
        title = (item.get("title") or "").strip()
        raw_dt = (item.get("date") or "").strip()
        if not (title and raw_dt):
            continue
        try:
            dt = datetime.fromisoformat(raw_dt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            dt_utc = dt.astimezone(timezone.utc)
            ts = int(dt_utc.timestamp())
        except Exception:
            continue
        key = (ts, title)
        if key in seen:
            continue
        seen.add(key)
        events.append({
            "ts": ts,
            "utc": dt_utc.strftime("%Y-%m-%d %H:%M UTC"),
            "impact": impact,
            "title": title,
            "forecast": (item.get("forecast") or "").strip(),
            "previous": (item.get("previous") or "").strip(),
        })
    events.sort(key=lambda e: (e["ts"], 0 if e["impact"] == "High" else 1, e["title"]))
    return events


def usd_calendar(con):
    """Fetch upcoming USD High/Medium macro releases from ForexFactory (best-effort cached in meta_kv)."""
    now_s = int(time.time())
    all_raw = []
    errors = []
    primary_ok = False
    nextweek_ok = False
    for idx, url in enumerate(FF_CALENDAR_URLS):
        try:
            data = _get(url, timeout=15)
            if isinstance(data, list):
                all_raw.extend(data)
                if idx == 0:
                    primary_ok = True
                else:
                    nextweek_ok = True
            elif idx == 0:
                errors.append("thisweek: invalid JSON")
        except urllib.error.HTTPError as e:
            if idx == 0 or e.code != 404:
                errors.append(f"{'thisweek' if idx == 0 else 'nextweek'}: HTTP {e.code}")
        except Exception as e:
            errors.append(f"{'thisweek' if idx == 0 else 'nextweek'}: {type(e).__name__}")

    if not primary_ok and not all_raw:
        return CollectResult("usd-calendar", False, note="; ".join(errors) or "calendar unavailable")

    events = _parse_ff_calendar_events(all_raw)
    payload = {"fetched_ts": now_s, "events": events, "nextweek_ok": nextweek_ok}
    con.execute("INSERT OR REPLACE INTO meta_kv VALUES ('usd_calendar', ?)", (json.dumps(payload, ensure_ascii=False),))
    con.commit()
    return CollectResult(
        "usd-calendar",
        True,
        now_s,
        len(events),
        note="; ".join(errors),
        extra=payload,
    )


def fear_greed(con):
    """Alternative.me daily Crypto Fear & Greed Index (0-100, free keyless JSON)."""
    from store import put_macro
    try:
        now_s = int(time.time())
        d = _get("https://api.alternative.me/fng/?limit=7&format=json", timeout=15)
        items = d.get("data") or []
        rows = []
        latest_cls = None
        for idx, it in enumerate(items):
            val = int(it["value"])
            ts = int(it["timestamp"])
            if not (0 <= val <= 100) or ts > now_s + 300:
                continue
            rows.append((ts, float(val)))
            if idx == 0:
                latest_cls = (it.get("value_classification") or "").strip() or None
        if not rows:
            return CollectResult("fear-greed", False, note="empty")
        rows.sort()
        put_macro(con, "FNG", rows)
        latest_ts, latest_val = rows[-1]
        return CollectResult(
            "fear-greed",
            True,
            int(latest_ts),
            len(rows),
            extra={"value": int(latest_val), "classification": latest_cls, "ts": int(latest_ts)},
        )
    except Exception as e:
        return CollectResult("fear-greed", False, note=f"{type(e).__name__}: {e}")


# (chart_id, is_snapshot, [(json_field, extra_key, store_table, db_metric, min_val, max_val), ...])
KOTE_CHARTS = [
    ("exchange-netflow", False, [("exNetBtc", "exNetBtc", "onchain", "KoteExNetBtc", -2_000_000.0, 2_000_000.0)]),
    ("whale-to-exchange", False, [("whaleToExBtc", "whaleToExBtc", "onchain", "KoteWhaleToExBtc", 0.0, 2_000_000.0)]),
    ("exchange-whale-ratio", False, [("whaleRatio", "whaleRatio", "onchain", "KoteWhaleRatio", 0.0, 1.0)]),
    ("nupl", False, [("nupl", "nupl", "onchain", "KoteNUPL", -5.0, 1.0)]),
    ("supply-in-profit", True, [("profitPct", "profitPct", "onchain", "KoteSupplyProfitPct", 0.0, 100.0)]),
    ("realized-price-by-age", False, [("rp2yUsd", "rp2yUsd", "onchain", "KoteRP2YUsd", 100.0, 5_000_000.0)]),
    ("power-law-cycle", False, [
        ("deviationPct", "deviationPct", "macro", "KotePowerLawGapPct", -100.0, 2000.0),
        ("btcGoldZ52", "btcGoldZ52", "macro", "KoteBtcGoldZ52", -15.0, 15.0),
    ]),
]

KOTE_FIELD_BOUNDS = {
    fk: (lo, hi)
    for _, _, maps in KOTE_CHARTS
    for fk, _, _, _, lo, hi in maps
}


def _parse_kote_ts(raw_ts, now_s=None):
    """Parse Kote UTC date ('YYYY-MM-DD') or ISO timestamp to epoch int, rejecting future stamps."""
    if not raw_ts:
        return None
    now_s = int(now_s if now_s is not None else time.time())
    s = str(raw_ts).strip()
    try:
        if len(s) == 10 and s[4] == "-" and s[7] == "-":
            ts = int(calendar.timegm(time.strptime(s, "%Y-%m-%d")))
        else:
            dt = datetime.fromisoformat(s.replace("Z", "+00:00"))
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            ts = int(dt.astimezone(timezone.utc).timestamp())
        return ts if ts <= now_s + 300 else None
    except Exception:
        return None


def _extract_kote_latest(payload, field_keys, now_s=None, bounds=None):
    """Extract latest closed non-null numeric fields from a Kote Charts series or snapshot payload."""
    now_s = int(now_s if now_s is not None else time.time())
    bounds_map = KOTE_FIELD_BOUNDS if bounds is None else bounds
    if not isinstance(payload, dict) or payload.get("success") is False:
        return {}
    data = payload.get("data") if isinstance(payload.get("data"), dict) else payload
    if not isinstance(data, dict):
        return {}

    def _in_bounds(fk, fv):
        if not math.isfinite(fv):
            return False
        b = bounds_map.get(fk) if bounds_map else None
        if b is not None and not (b[0] <= fv <= b[1]):
            return False
        return True

    out = {}
    series = data.get("series")
    if isinstance(series, list):
        for pt in reversed(series):
            if not isinstance(pt, dict) or pt.get("partial") is True:
                continue
            raw_t = pt.get("t") or pt.get("date") or pt.get("timestamp")
            ts = _parse_kote_ts(raw_t, now_s=now_s)
            if ts is None:
                continue
            # Daily YYYY-MM-DD series bars only close once their full 24h UTC window completes
            if isinstance(raw_t, str) and len(raw_t.strip()) == 10 and ts + 86400 > now_s:
                continue
            for fk in field_keys:
                if fk in out:
                    continue
                val = pt.get(fk)
                if val is None or isinstance(val, bool):
                    continue
                try:
                    fv = float(val)
                except (TypeError, ValueError):
                    continue
                if _in_bounds(fk, fv):
                    out[fk] = (fv, ts)
            if len(out) == len(field_keys):
                break
        return out

    # Snapshot shape (e.g., supply-in-profit) or items list
    snap_candidates = [data]
    for sub_k in ("snapshot", "latest"):
        if isinstance(data.get(sub_k), dict):
            snap_candidates.insert(0, data[sub_k])
    if isinstance(data.get("items"), list) and data["items"] and isinstance(data["items"][-1], dict):
        snap_candidates.insert(0, data["items"][-1])

    fallback_ts = (
        _parse_kote_ts(data.get("completeThrough"), now_s=now_s)
        or _parse_kote_ts(data.get("lastT"), now_s=now_s)
        or _parse_kote_ts(data.get("asOf"), now_s=now_s)
    )
    for cand in snap_candidates:
        ts = _parse_kote_ts(cand.get("t") or cand.get("date") or cand.get("asOf") or cand.get("lastT"), now_s=now_s) or fallback_ts
        if ts is None:
            continue
        for fk in field_keys:
            if fk in out:
                continue
            val = cand.get(fk)
            if val is None or isinstance(val, bool):
                continue
            try:
                fv = float(val)
            except (TypeError, ValueError):
                continue
            if _in_bounds(fk, fv):
                out[fk] = (fv, ts)
    return out


def kote_onchain(con):
    """Kote Charts on-chain & cycle metrics (requires free KOTE_API_KEY secret; graceful None when absent/error)."""
    from store import put_macro, put_onchain

    key = os.getenv("KOTE_API_KEY", "").strip()
    if not key:
        return CollectResult("kote", False, note="no KOTE_API_KEY set — Kote Charts fields unavailable")

    now_s = int(time.time())
    from_day = (datetime.fromtimestamp(now_s, tz=timezone.utc) - timedelta(days=30)).strftime("%Y-%m-%d")
    headers = {"X-API-Key": key, "User-Agent": UA["User-Agent"]}

    extra = {}
    notes = []
    stamp = 0
    onchain_stamps = []
    cycle_stamps = []

    for idx, (chart_id, is_snapshot, mappings) in enumerate(KOTE_CHARTS):
        if idx > 0:
            time.sleep(0.4)  # Stay well below Kote's 3 req/s rate limit
        url = f"https://kotecharts.com/api/v1/public/charts/{chart_id}"
        if not is_snapshot:
            url += f"?from={from_day}&granularity=day"

        payload = None
        for attempt in range(2):
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=15) as r:
                    payload = json.loads(r.read().decode("utf-8", "replace"))
                break
            except urllib.error.HTTPError as e:
                if e.code == 429 and attempt == 0:
                    retry_after = float(e.headers.get("Retry-After") or 1.2)
                    time.sleep(min(max(retry_after, 0.5), 5.0))
                    continue
                notes.append(f"{chart_id}: HTTP {e.code}")
                break
            except Exception as e:
                notes.append(f"{chart_id}: {type(e).__name__}")
                break

        if not payload:
            continue

        extracted = _extract_kote_latest(payload, [m[0] for m in mappings], now_s=now_s)
        for fk, ex_k, tbl, db_metric, _lo, _hi in mappings:
            if fk not in extracted:
                notes.append(f"{chart_id}.{fk}: empty_or_out_of_range")
                continue
            val, ts = extracted[fk]
            day_ts = (ts // 86400) * 86400
            if tbl == "onchain":
                put_onchain(con, db_metric, [(day_ts, val)])
                if not is_snapshot:
                    onchain_stamps.append(ts)
            else:
                put_macro(con, db_metric, [(day_ts, val)])
                cycle_stamps.append(ts)
            extra[ex_k] = val
            extra[f"{ex_k}_ts"] = ts
            stamp = max(stamp, ts)

    if extra.get("exNetBtc_ts"):
        extra["exchange_netflow_ts"] = extra["exNetBtc_ts"]
    if onchain_stamps:
        extra["kote_daily_ts"] = min(onchain_stamps)
    elif extra.get("profitPct_ts"):
        extra["kote_daily_ts"] = extra["profitPct_ts"]
    if cycle_stamps:
        extra["cycle_ts"] = min(cycle_stamps)

    found = sum(1 for _, _, maps in KOTE_CHARTS for _, ex_k, _, _, _, _ in maps if ex_k in extra)
    return CollectResult("kote", found > 0, stamp, found, note="; ".join(notes), extra=extra)
