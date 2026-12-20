"""An independent, self-contained BTCUSDT candle packet. All times in UTC."""
from hashlib import sha256
import json
import math
from sources import COLUMNS, VENUE, SYMBOL, WINDOWS, DAY, FOUR, iso, validate

TITLE = "VWAP Shield Strategy v1.0"
SCHEMA = "shield.candles/1"


def digest(obj):
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), allow_nan=False)
    return sha256(raw.encode()).hexdigest()


def series_info(rows, interval, cutoff):
    width, target, minimum = WINDOWS[interval]
    expected = cutoff // width * width
    if len(rows) > target:
        raise ValueError("Packet exceeds the configured window")
    times = []
    for row in rows:
        validate(row, width)
        stamp = row[0]
        if stamp + width > expected:
            raise ValueError("Future or unfinished candle")
        if times and stamp <= times[-1]:
            raise ValueError("Duplicate or unordered open time")
        times.append(stamp)
    last_end = times[-1] + width if times else None
    consecutive = 0
    for stamp in reversed(times):
        if stamp != expected - (consecutive + 1) * width:
            break
        consecutive += 1
    gaps = sum((b-a)//width-1 for a,b in zip(times,times[1:]))
    if not times:
        state = "MISSING"
    elif last_end != expected:
        state = "STALE"
    elif gaps:
        state = "INCOMPLETE"
    elif consecutive < minimum:
        state = "WARMING_UP"
    else:
        state = "READY"
    return dict(status=state, count=len(rows), target=target, minimum=minimum,
                consecutive=consecutive, shortfall=max(0, minimum-consecutive),
                missing_inside=gaps, last_open=iso(times[-1]) if times else None,
                last_close_at=iso(last_end) if last_end else None,
                expected_close_at=iso(expected), last_close=rows[-1][4] if rows else None)


def daily_check(bars):
    four = {r[0]:r for r in bars["4h"]}
    checked = 0
    for day in bars["1d"]:
        group = [four.get(day[0]+j*FOUR) for j in range(6)]
        if None in group:
            continue
        calculated = [group[0][1], max(r[2] for r in group), min(r[3] for r in group),
                      group[-1][4], sum(r[5] for r in group), sum(r[6] for r in group)]
        if any(not math.isclose(a,b,rel_tol=1e-10,abs_tol=1e-6)
               for a,b in zip(day[1:], calculated)):
            raise ValueError(f"Daily and 4H OHLCV disagree for {iso(day[0])}")
        checked += 1
    return checked


def build(observed, bars):
    if type(observed) is not int or observed <= 0 or set(bars) != set(WINDOWS):
        raise ValueError("Invalid packet timestamp or timeframes")
    end = observed // FOUR * FOUR
    summary = {k:series_info(bars[k], k, end) for k in WINDOWS}
    states = {v['status'] for v in summary.values()}
    status = next(s for s in ["MISSING","STALE","INCOMPLETE","WARMING_UP","READY"] if s in states)
    packet = dict(product=TITLE, schema=SCHEMA, venue=VENUE, instrument="spot", symbol=SYMBOL,
                  observed_unix_s=observed, observed_utc=iso(observed), assessed_close_utc=iso(end),
                  assessed_close_myt=iso(end,8), lag_seconds=observed-end, data_status=status,
                  history=summary, matched_days=daily_check(bars), columns=COLUMNS, candles=bars)
    packet["sha256"] = digest(packet)
    return packet


def verify(packet):
    # Rebuild the metadata instead of trusting caller-supplied counts, quality or venue.
    expected = build(packet["observed_unix_s"],packet["candles"])
    if digest(packet) != digest(expected):
        raise ValueError("Packet hash, venue, metadata or schema mismatch")
    return expected


def describe(packet):
    lines = [f"# {TITLE}", "", "Binance Spot BTCUSDT", "",
        f"4H close {packet['assessed_close_utc']} / {packet['assessed_close_myt']} MYT",
        f"Collected {packet['observed_utc']} | Data {packet['data_status']}", "",
        "| Series | Count | Target | Minimum | Consecutive | Missing inside | Shortfall | Last close (USDT) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|"]
    for name, h in packet["history"].items():
        values = (h[k] for k in ['count','target','minimum','consecutive','missing_inside','shortfall','last_close'])
        lines.append("| "+name+" | "+" | ".join("Unavailable" if v is None else str(v) for v in values)+" |")
    lines.extend(["", f"{packet['matched_days']} daily candles independently matched their six 4H components.",
                  f"Packet SHA-256 `{packet['sha256']}`",""])
    return "\n".join(lines)
