"""Public Binance Spot candle collection adapted from Navigator v1.3. No trading API."""
import json
import math
import time
import urllib.request
from urllib.parse import urlencode
from datetime import datetime, timezone, timedelta

HOST = "https://data-api.binance.vision/api/v3/"
VENUE, SYMBOL = "binance", "BTCUSDT"
FOUR, DAY = 14400, 86400
# seconds, collection target, minimum consecutive closed bars
WINDOWS = {"4h": (FOUR, 800, 750), "1d": (DAY, 500, 120)}
COLUMNS = ["open_unix_s", "open", "high", "low", "close", "btc_volume", "usdt_volume"]


def iso(seconds, offset=0):
    return datetime.fromtimestamp(seconds, timezone(timedelta(hours=offset))).isoformat()


def fetch(resource, **params):
    url = HOST + resource + ("?" + urlencode(params) if params else "")
    request = urllib.request.Request(url, headers={"User-Agent": "VWAP-Shield-Strategy/1.0"})
    with urllib.request.urlopen(request, timeout=35) as response:
        return json.loads(response.read().decode("utf-8"))


def validate(row, width):
    if len(row) != 7 or type(row[0]) is not int or row[0] <= 0 or row[0] % width:
        raise ValueError("Invalid UTC candle opening or field count")
    _, op, hi, lo, close, vol, quote = row
    if any(type(x) not in (int, float) or not math.isfinite(x) or x <= 0 for x in row[1:]):
        raise ValueError("Unavailable, zero or invalid OHLC or volume")
    if not lo <= min(op, close) <= max(op, close) <= hi:
        raise ValueError("Inconsistent price range")
    if not lo - 0.01 <= quote / vol <= hi + 0.01:
        raise ValueError("Volume-weighted price lies outside the candle")


def decode(raw, interval, cutoff):
    width, target, _ = WINDOWS[interval]
    if not isinstance(raw, list) or not raw:
        raise ValueError(f"No {interval} candles from Binance")
    rows = []
    for bar in raw:
        if not isinstance(bar, list) or len(bar) < 8 or type(bar[0]) is not int or type(bar[6]) is not int:
            raise ValueError("Invalid Binance kline")
        start = bar[0]
        if start % (width * 1000) or bar[6] + 1 != start + width * 1000:
            raise ValueError("Unexpected Binance candle boundary")
        if bar[6] >= cutoff * 1000:
            continue
        parsed = [start // 1000, *[float(bar[k]) for k in (1, 2, 3, 4, 5, 7)]]
        validate(parsed, width)
        if rows and parsed[0] <= rows[-1][0]:
            raise ValueError("Duplicate or out-of-order candle")
        rows.append(parsed)
    return rows[-target:]


def collect(get=fetch, clock=time.time):
    # Capture one clock before both calls, so a run spanning midnight cannot look ahead.
    server = get("time")["serverTime"] // 1000
    if abs(clock() - server) > 90:
        raise ValueError("Local and Binance clocks differ by over 90 seconds")
    cutoff = server // FOUR * FOUR
    bars = {}
    for key, (_, target, _) in WINDOWS.items():
        raw = get("klines", symbol=SYMBOL, interval=key, limit=target + 1)
        bars[key] = decode(raw, key, cutoff)
    if int(clock()) // FOUR * FOUR != cutoff:
        raise ValueError("Collection crossed a 4H boundary. Retry with a fresh timestamp.")
    return server, bars
