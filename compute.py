"""Strictly causal technical indicators.

Authoritative functions (*_ewm, true_range_series, rolling_vwap_hlc3_series) match
ctc_backtest_lab/strategies/_indicators.py and tier1_5_vwap_shield.py verbatim,
using pandas-equivalent ewm(adjust=False, min_periods=length) initialization.

Prototype SMA-seeded functions (ema, atr, vwap_quote_base, vwap_close) are retained
solely as optional secondary diagnostics and have zero influence on strategy signals.
"""

from __future__ import annotations

import math
from typing import List, Optional, Sequence


# ---------------------------------------------------------------------------
# Authoritative indicators (matching ctc_backtest_lab/_indicators.py verbatim)
# ---------------------------------------------------------------------------

def ema_ewm_series(vals: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Standard causal EMA matching pandas Series.ewm(span=length, adjust=False, min_periods=length).mean()."""
    if length <= 0:
        raise ValueError("EMA length must be positive")
    alpha = 2.0 / (float(length) + 1.0)
    out: List[Optional[float]] = []
    state: Optional[float] = None
    count = 0
    for v in vals:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            # adjust=False preserves prior state across missing values without incrementing min_periods
            out.append(state if count >= length else None)
            continue
        fv = float(v)
        if state is None:
            state = fv
        else:
            state = alpha * fv + (1.0 - alpha) * state
        count += 1
        out.append(state if count >= length else None)
    return out


def rma_ewm_series(vals: Sequence[Optional[float]], length: int) -> List[Optional[float]]:
    """Wilder RMA matching pandas Series.ewm(alpha=1.0/length, adjust=False, min_periods=length).mean()."""
    if length <= 0:
        raise ValueError("RMA length must be positive")
    alpha = 1.0 / float(length)
    out: List[Optional[float]] = []
    state: Optional[float] = None
    count = 0
    for v in vals:
        if v is None or (isinstance(v, float) and math.isnan(v)):
            out.append(state if count >= length else None)
            continue
        fv = float(v)
        if state is None:
            state = fv
        else:
            state = alpha * fv + (1.0 - alpha) * state
        count += 1
        out.append(state if count >= length else None)
    return out


def true_range_series(bars: Sequence[Sequence[float]]) -> List[float]:
    """Causal True Range matching _indicators.true_range (bar 0 uses high - low)."""
    out: List[float] = []
    for i, bar in enumerate(bars):
        hi, lo = float(bar[2]), float(bar[3])
        if i == 0:
            out.append(hi - lo)
        else:
            pc = float(bars[i - 1][4])
            out.append(max(hi - lo, abs(hi - pc), abs(lo - pc)))
    return out


def atr_wilder_ewm_series(bars: Sequence[Sequence[float]], length: int = 14) -> List[Optional[float]]:
    """Wilder-smoothed ATR series matching _indicators.atr_wilder verbatim."""
    return rma_ewm_series(true_range_series(bars), length)


def rolling_vwap_hlc3_series(bars: Sequence[Sequence[float]], window: int = 90) -> List[Optional[float]]:
    """Rolling VWAP using typical price (H + L + C) / 3 weighted by base BTC volume."""
    if window <= 0:
        raise ValueError("VWAP window must be positive")
    out: List[Optional[float]] = []
    pv_vals: List[float] = []
    v_vals: List[float] = []
    pv_sum = 0.0
    v_sum = 0.0
    for i, bar in enumerate(bars):
        hi, lo, cl, vol = float(bar[2]), float(bar[3]), float(bar[4]), float(bar[5])
        tp = (hi + lo + cl) / 3.0
        pv = tp * vol
        pv_vals.append(pv)
        v_vals.append(vol)
        pv_sum += pv
        v_sum += vol
        if i >= window:
            pv_sum -= pv_vals[i - window]
            v_sum -= v_vals[i - window]
        if i + 1 < window or v_sum == 0.0:
            out.append(None)
        else:
            out.append(pv_sum / v_sum)
    return out


def vwap_slope_series(vwap_series: Sequence[Optional[float]], slope_window: int = 12) -> List[Optional[float]]:
    """Causal rolling VWAP slope: vwap[t] - vwap[t - slope_window]."""
    out: List[Optional[float]] = []
    for i, val in enumerate(vwap_series):
        if i < slope_window or val is None or vwap_series[i - slope_window] is None:
            out.append(None)
        else:
            out.append(val - vwap_series[i - slope_window])  # type: ignore[operator]
    return out


# ---------------------------------------------------------------------------
# Optional secondary diagnostics (SMA-seeded & alternative VWAPs)
# ---------------------------------------------------------------------------

def ema(vals: Sequence[float], n: int) -> Optional[float]:
    """SMA-seeded EMA (ChatGPT prototype diagnostic; NOT used by strategy signals)."""
    if len(vals) < n:
        return None
    k = 2.0 / (n + 1.0)
    e = sum(vals[:n]) / n
    for v in vals[n:]:
        e = v * k + e * (1.0 - k)
    return e


def _wilder_rma_sma(vals: Sequence[float], n: int) -> float:
    val = sum(vals[:n]) / n
    for v in vals[n:]:
        val = (val * (n - 1) + v) / n
    return val


def true_ranges(bars: Sequence[Sequence[float]]) -> List[float]:
    """True ranges skipping bar 0 (ChatGPT prototype diagnostic)."""
    out: List[float] = []
    for i in range(1, len(bars)):
        h, l = float(bars[i][2]), float(bars[i][3])
        pc = float(bars[i - 1][4])
        out.append(max(h - l, abs(h - pc), abs(l - pc)))
    return out


def atr(bars: Sequence[Sequence[float]], n: int = 14) -> Optional[float]:
    """SMA-seeded Wilder ATR skipping bar 0 (ChatGPT prototype diagnostic)."""
    tr = true_ranges(bars)
    if len(tr) < n:
        return None
    return _wilder_rma_sma(tr, n)


def vwap_quote_base(bars: Sequence[Sequence[float]], window: int = 90) -> Optional[float]:
    """sum(quote_volume) / sum(btc_volume) over last `window` bars (diagnostic only)."""
    if len(bars) < window:
        return None
    tail = bars[-window:]
    v_sum = sum(float(r[5]) for r in tail)
    if v_sum == 0.0:
        return None
    return sum(float(r[6]) for r in tail) / v_sum


def vwap_close(bars: Sequence[Sequence[float]], window: int = 90) -> Optional[float]:
    """Close price weighted by base BTC volume over last `window` bars (diagnostic only)."""
    if len(bars) < window:
        return None
    tail = bars[-window:]
    v_sum = sum(float(r[5]) for r in tail)
    if v_sum == 0.0:
        return None
    return sum(float(r[4]) * float(r[5]) for r in tail) / v_sum
