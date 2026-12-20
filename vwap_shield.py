"""Authoritative VWAP Shield Strategy v1.0 evaluator.

Faithfully reproduces ctc_backtest_lab/strategies/tier1_5_vwap_shield.py:
  - Rolling 90-bar (15-day) HLC3 VWAP weighted by base BTC volume
  - Causal 12-bar (48-hour) VWAP slope (> 0 required for entry only)
  - Causal 1D 120-EMA (ewm(adjust=False)) shifted by 1 full UTC day and
    aligned by 4H bar OPEN timestamp:
        daily_ema.shift(1).reindex(out.index, method="ffill")
  - Wilder ATR(14) (ewm(alpha=1/14, adjust=False))
  - Symmetric +/- 0.50 * ATR hysteresis band
  - Fixed entry-latched stop-loss at close - 3.0 * ATR on signal == 1 bars

Shareable evaluations remain stateless regarding personal holdings (position = "UNKNOWN").
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence

import compute
import pack
from sources import DAY, FOUR, iso

VERSION = "tier1_5_vwap_shield@1.0.0"

PARAMS: Dict[str, Any] = {
    "vwap_window": 90,
    "slope_window": 12,
    "macro_ema_days": 120,
    "atr_len": 14,
    "buffer_atr": 0.50,
    "atr_sl_mult": 3.0,
}

RULES_STATUS = "VERIFIED"

SOURCE_REFERENCES: Dict[str, str] = {
    "tier1_5_vwap_shield.py": "34295770506b289aebe5f20553f4616b99034e8244bad53e07d899555a2e474",
    "_indicators.py": "9692c3b8793e7cfa0b9704a57f608e804b47c89ddceb457a65e2f43cc18da22a",
    "engine.py": "5ea4160815cfc2ea578fac3582f11652a31bcb62e1e52a9aabcb7b03b70f164a",
}


def pct(close: float, level: float) -> float:
    return (close / level - 1.0) * 100.0


def align_macro_ema(
    four_h_bars: Sequence[Sequence[float]],
    daily_bars: Sequence[Sequence[float]],
    macro_ema_days: int = PARAMS["macro_ema_days"],
) -> List[Dict[str, Any]]:
    """Replicate daily_ema.shift(1).reindex(out.index, method='ffill') exactly.

    Each 4H bar is keyed by its UTC open timestamp `bar_open_s`.
    Its UTC day open is `day_open = (bar_open_s // DAY) * DAY`.
    The shifted daily EMA uses the latest completed daily candle with
    `daily_open_s <= day_open - DAY` (i.e. daily close timestamp <= day_open).
    """
    daily_closes = [float(r[4]) for r in daily_bars]
    daily_ema_vals = compute.ema_ewm_series(daily_closes, macro_ema_days)
    daily_times = [int(r[0]) for r in daily_bars]

    aligned: List[Dict[str, Any]] = []
    d_idx = -1
    n_days = len(daily_times)
    for bar in four_h_bars:
        bar_open = int(bar[0])
        day_open = (bar_open // DAY) * DAY
        max_ref_open = day_open - DAY
        while d_idx + 1 < n_days and daily_times[d_idx + 1] <= max_ref_open:
            d_idx += 1
        if d_idx >= 0 and daily_ema_vals[d_idx] is not None:
            ref_open = daily_times[d_idx]
            aligned.append(
                {
                    "ema120": daily_ema_vals[d_idx],
                    "daily_ref_open_s": ref_open,
                    "daily_ref_close_s": ref_open + DAY,
                }
            )
        else:
            aligned.append(
                {
                    "ema120": None,
                    "daily_ref_open_s": None,
                    "daily_ref_close_s": None,
                }
            )
    return aligned


def generate_signal_rows(
    four_h_bars: Sequence[Sequence[float]],
    daily_bars: Sequence[Sequence[float]],
    params: Optional[Dict[str, Any]] = None,
) -> List[Dict[str, Any]]:
    """Compute full per-bar indicator, condition, signal, and stop_loss series."""
    p = PARAMS if params is None else params
    vwap_w = int(p["vwap_window"])
    slope_w = int(p["slope_window"])
    ema_days = int(p["macro_ema_days"])
    atr_len = int(p["atr_len"])
    buf_mult = float(p["buffer_atr"])
    sl_mult = float(p["atr_sl_mult"])

    vwap_vals = compute.rolling_vwap_hlc3_series(four_h_bars, vwap_w)
    slope_vals = compute.vwap_slope_series(vwap_vals, slope_w)
    atr_vals = compute.atr_wilder_ewm_series(four_h_bars, atr_len)
    macro_rows = align_macro_ema(four_h_bars, daily_bars, ema_days)

    rows: List[Dict[str, Any]] = []
    for i, bar in enumerate(four_h_bars):
        open_s = int(bar[0])
        close = float(bar[4])
        vwap = vwap_vals[i]
        slope = slope_vals[i]
        atr = atr_vals[i]
        m = macro_rows[i]
        ema120 = m["ema120"]

        valid = (
            vwap is not None
            and slope is not None
            and atr is not None
            and ema120 is not None
        )
        if valid:
            upper = vwap + buf_mult * atr  # type: ignore[operator]
            lower = vwap - buf_mult * atr  # type: ignore[operator]
            c_gt_ema = close > ema120  # type: ignore[operator]
            c_gt_upper = close > upper
            slope_pos = slope > 0.0  # type: ignore[operator]
            c_lt_ema = close < ema120  # type: ignore[operator]
            c_lt_lower = close < lower

            enter_cond = c_gt_ema and c_gt_upper and slope_pos
            exit_cond = c_lt_ema or c_lt_lower

            sig = 0
            if exit_cond:
                sig = -1
            if enter_cond:
                sig = 1
            sl = (close - sl_mult * atr) if sig == 1 else None  # type: ignore[operator]
        else:
            upper = None
            lower = None
            c_gt_ema = None
            c_gt_upper = None
            slope_pos = None
            c_lt_ema = None
            c_lt_lower = None
            enter_cond = False
            exit_cond = False
            sig = 0
            sl = None

        rows.append(
            {
                "open_unix_s": open_s,
                "close_unix_s": open_s + FOUR,
                "open": float(bar[1]),
                "high": float(bar[2]),
                "low": float(bar[3]),
                "close": close,
                "vwap90_hlc3": vwap,
                "vwap_slope_12": slope,
                "atr14": atr,
                "ema120": ema120,
                "daily_ref_open_s": m["daily_ref_open_s"],
                "daily_ref_close_s": m["daily_ref_close_s"],
                "upper": upper,
                "lower": lower,
                "valid": valid,
                "cond_close_gt_ema": c_gt_ema,
                "cond_close_gt_upper": c_gt_upper,
                "cond_slope_pos": slope_pos,
                "cond_close_lt_ema": c_lt_ema,
                "cond_close_lt_lower": c_lt_lower,
                "enter_cond": enter_cond,
                "exit_cond": exit_cond,
                "signal": sig,
                "stop_loss": sl,
            }
        )
    return rows


def levels(
    four_h_bars: Sequence[Sequence[float]],
    daily_bars: Sequence[Sequence[float]],
) -> Dict[str, Any]:
    """Compute authoritative latest-bar diagnostics plus isolated secondary diagnostics."""
    rows = generate_signal_rows(four_h_bars, daily_bars)
    last = rows[-1]
    if not last["valid"]:
        raise ValueError("Insufficient warmed-up history for authoritative VWAP Shield levels.")

    close = float(last["close"])
    vwap = float(last["vwap90_hlc3"])
    slope = float(last["vwap_slope_12"])
    atr = float(last["atr14"])
    ema120 = float(last["ema120"])
    upper = float(last["upper"])
    lower = float(last["lower"])
    buf = float(PARAMS["buffer_atr"]) * atr

    # Secondary diagnostics ONLY — strictly zero influence on strategy signals
    vwap_qb = compute.vwap_quote_base(four_h_bars, int(PARAMS["vwap_window"]))
    vwap_cl = compute.vwap_close(four_h_bars, int(PARAMS["vwap_window"]))
    # Use the exact same bar-open-aligned daily slice for SMA-seeded EMA120 comparison
    ref_open_s = int(last["daily_ref_open_s"])
    ref_daily_closes = [float(r[4]) for r in daily_bars if int(r[0]) <= ref_open_s]
    ema_sma = compute.ema(ref_daily_closes, int(PARAMS["macro_ema_days"]))
    atr_sma = compute.atr(four_h_bars, int(PARAMS["atr_len"]))

    # Also expose the latest closed daily bar at assessment time for transparency
    latest_closed_daily = daily_bars[-1] if daily_bars else None
    sig = int(last["signal"])
    hyp_stop = float(last["stop_loss"]) if sig == 1 and last["stop_loss"] is not None else None

    return {
        "close": close,
        "vwap90_hlc3": vwap,
        "vwap_slope_12": slope,
        "vwap_slope_direction": "RISING" if slope > 0.0 else ("FALLING" if slope < 0.0 else "FLAT"),
        "vwap_slope_pct": (slope / (vwap - slope)) * 100.0 if (vwap - slope) != 0.0 else 0.0,
        "ema120": ema120,
        "atr14": atr,
        "atr_percent": (atr / close) * 100.0,
        "buffer": buf,
        "upper": upper,
        "lower": lower,
        "vs_vwap_pct": pct(close, vwap),
        "vs_upper_pct": pct(close, upper),
        "vs_lower_pct": pct(close, lower),
        "vs_ema_pct": pct(close, ema120),
        "cond_close_gt_ema": bool(last["cond_close_gt_ema"]),
        "cond_close_gt_upper": bool(last["cond_close_gt_upper"]),
        "cond_slope_pos": bool(last["cond_slope_pos"]),
        "cond_close_lt_ema": bool(last["cond_close_lt_ema"]),
        "cond_close_lt_lower": bool(last["cond_close_lt_lower"]),
        "entry_conditions_met": bool(last["enter_cond"]),
        "exit_conditions_met": bool(last["exit_cond"]),
        "market_signal": sig,
        "market_signal_label": "BUY_TRIGGER" if sig == 1 else ("EXIT_TRIGGER" if sig == -1 else "NEUTRAL"),
        "hypothetical_entry_stop_loss": hyp_stop,
        "hypothetical_stop_distance_pct": pct(hyp_stop, close) if hyp_stop is not None else None,
        "daily_ref_open_utc": iso(int(last["daily_ref_open_s"])),
        "daily_ref_close_utc": iso(int(last["daily_ref_close_s"])),
        "daily_ref_open_myt": iso(int(last["daily_ref_open_s"]), 8),
        "daily_ref_close_myt": iso(int(last["daily_ref_close_s"]), 8),
        "latest_closed_daily_close_utc": iso(int(latest_closed_daily[0]) + DAY) if latest_closed_daily else None,
        "latest_closed_daily_close": float(latest_closed_daily[4]) if latest_closed_daily else None,
        "secondary_diagnostics": {
            "vwap90_quote_base": vwap_qb,
            "vwap90_close": vwap_cl,
            "ema120_sma_seeded": ema_sma,
            "atr14_sma_seeded": atr_sma,
        },
    }


def evaluate(
    packet: Dict[str, Any],
    cutoff: Optional[int] = None,
    pack_label: Optional[str] = None,
) -> Dict[str, Any]:
    """Evaluate a verified packet at its own close or an earlier completed 4H cutoff."""
    p = pack.verify(packet)
    end = p["observed_unix_s"] // FOUR * FOUR
    if cutoff is not None:
        if type(cutoff) is not int or cutoff % FOUR or cutoff > end:
            raise ValueError("Require a completed 4H boundary no later than the observation")
        end = cutoff
        p = pack.build(
            end,
            {
                k: [r for r in bars if r[0] + (FOUR if k == "4h" else DAY) <= end]
                for k, bars in p["candles"].items()
            },
        )
    state = p["data_status"]
    diag: Optional[Dict[str, Any]] = None
    recent_bars: List[Dict[str, Any]] = []
    signal_streak_bars: Optional[int] = None
    signal_streak_capped = False
    if state == "READY":
        full_rows = generate_signal_rows(p["candles"]["4h"], p["candles"]["1d"])
        diag = levels(p["candles"]["4h"], p["candles"]["1d"])
        # Compute streak of current market signal across warmed-up bars
        cur_sig = int(full_rows[-1]["signal"])
        streak = 0
        for row in reversed(full_rows):
            if not row["valid"]:
                break
            if int(row["signal"]) == cur_sig:
                streak += 1
            else:
                break
        signal_streak_bars = streak
        # Did we hit the beginning of valid history without seeing a different signal?
        first_valid_idx = next((idx for idx, r in enumerate(full_rows) if r["valid"]), len(full_rows))
        signal_streak_capped = streak == (len(full_rows) - first_valid_idx)
        for row in full_rows[-12:]:
            if not row["valid"]:
                continue
            recent_bars.append(
                {
                    "close_utc": iso(int(row["close_unix_s"])),
                    "close_sgt": iso(int(row["close_unix_s"]), 8),
                    "close": float(row["close"]),
                    "vwap90_hlc3": float(row["vwap90_hlc3"]),
                    "vwap_slope_12": float(row["vwap_slope_12"]),
                    "upper": float(row["upper"]),
                    "lower": float(row["lower"]),
                    "ema120": float(row["ema120"]),
                    "atr14": float(row["atr14"]),
                    "signal": int(row["signal"]),
                }
            )
        diag["signal_streak_bars"] = signal_streak_bars
        diag["signal_streak_capped"] = signal_streak_capped
        diag["recent_bars"] = recent_bars
        diag["gaps_usd"] = {
            "close_minus_ema120": float(diag["close"]) - float(diag["ema120"]),
            "close_minus_vwap90": float(diag["close"]) - float(diag["vwap90_hlc3"]),
            "close_minus_upper": float(diag["close"]) - float(diag["upper"]),
            "close_minus_lower": float(diag["close"]) - float(diag["lower"]),
        }

    if diag is not None:
        verified_entry = bool(diag["entry_conditions_met"])
        verified_exit = bool(diag["exit_conditions_met"])
        verified_signal = int(diag["market_signal"])
        hyp_stop = diag["hypothetical_entry_stop_loss"]
        daily_ref_utc = diag["daily_ref_close_utc"]
        reason = (
            "Authoritative rules verified against tier1_5_vwap_shield.py. "
            "Shareable assessment is stateless (position = UNKNOWN): "
            "market trigger only; personal holdings and active stops stay strictly local."
        )
    else:
        verified_entry = None
        verified_exit = None
        verified_signal = None
        hyp_stop = None
        daily_ref_utc = None
        reason = f"Market data status is {state}. Dependent strategy evaluation withheld."

    return {
        "product": pack.TITLE,
        "pack_label": pack_label or "REPLAY",
        "version": VERSION,
        "input_sha256": p["sha256"],
        "assessed_close_utc": iso(end),
        "assessed_close_sgt": iso(end, 8),
        "assessed_close_myt": iso(end, 8),
        "observed_utc": p["observed_utc"],
        "observed_sgt": iso(int(p["observed_unix_s"]), 8),
        "daily_close_utc": iso(end // DAY * DAY),
        "daily_ref_close_utc": daily_ref_utc,
        "data_status": state,
        "rules_status": RULES_STATUS,
        "position": "UNKNOWN",
        "position_status": "STATELESS_PUBLIC_VIEW",
        "params": dict(PARAMS),
        "source_sha256": dict(SOURCE_REFERENCES),
        "diagnostics": diag,
        "methods": {
            "vwap90": "90 closed 4H bars. Typical price (H+L+C)/3 weighted by base BTC volume.",
            "vwap_slope_12": "rolling_vwap[t] - rolling_vwap[t - 12] (48 hours). Entry requires > 0.0.",
            "ema120": (
                "120-day causal EMA (ewm span=120, adjust=False, min_periods=120) on UTC daily closes, "
                "shifted by 1 full day and aligned on 4H bar open timestamp."
            ),
            "atr14": "14-bar Wilder RMA (ewm alpha=1/14, adjust=False, min_periods=14) of True Range (bar 0 = H-L).",
            "entry": "close > macro_1d_ema AND close > rolling_vwap + 0.50*atr AND vwap_slope_12 > 0.0.",
            "exit": "close < macro_1d_ema OR close < rolling_vwap - 0.50*atr.",
            "stop_loss": (
                "Fixed entry-latched close - 3.0*atr computed on signal==1 bars; checked intrabar "
                "(low <= active_sl). Hypothetical only when position=UNKNOWN."
            ),
            "execution": "Signal on bar t close executes at bar t+1 open (0.10% fee + 0.05% slippage per side).",
        },
        "verified_signal": verified_signal,
        "verified_entry": verified_entry,
        "verified_exit": verified_exit,
        "hypothetical_entry_stop_loss": hyp_stop,
        "active_stop_loss": None,
        "unresolved": [],
        "reason": reason,
    }


def chart_points(packet: Dict[str, Any], limit: int = 48) -> List[Dict[str, Any]]:
    """Compute chart points matching evaluate(packet, cutoff) exactly at each bar."""
    packet = pack.verify(packet)
    if packet["data_status"] != "READY":
        return []
    h = packet["candles"]["4h"]
    d = packet["candles"]["1d"]
    points: List[Dict[str, Any]] = []
    for n in range(max(750, len(h) - limit + 1), len(h) + 1):
        end = int(h[n - 1][0]) + FOUR
        days = [r for r in d if int(r[0]) + DAY <= end]
        if len(days) >= 120:
            lv = levels(h[:n], days)
            points.append(
                {
                    "end": end,
                    "close": lv["close"],
                    "vwap90_hlc3": lv["vwap90_hlc3"],
                    "upper": lv["upper"],
                    "lower": lv["lower"],
                    "ema120": lv["ema120"],
                    "slope": lv["vwap_slope_12"],
                    "signal": lv["market_signal"],
                }
            )
    return points


def describe(packet: Dict[str, Any], result: Dict[str, Any], mode: str) -> str:
    """Build a complete, self-contained, AI-ready report (zero personal holdings)."""
    pack_label = result.get("pack_label", "REPLAY")
    obs_sgt = result.get("observed_sgt") or iso(int(packet["observed_unix_s"]), 8)
    parts = [
        f"# {pack.TITLE} · {pack_label}",
        "",
        f"- **Mode:** `{mode}`",
        f"- **Instrument:** Binance Spot `BTCUSDT` (unleveraged, long/flat only)",
        f"- **4H Bar Close:** `{packet['assessed_close_utc']}` / `{packet['assessed_close_myt']} SGT (UTC+8)`",
        f"- **Collected:** `{packet['observed_utc']}` / `{obs_sgt} SGT (UTC+8)` (lag `{packet['lag_seconds']}s`)",
        f"- **Data Status:** `{packet['data_status']}` (`{packet['history']['4h']['count']}` 4H / `{packet['history']['1d']['count']}` 1D bars, `{packet['matched_days']}` UTC days reconciled)",
        f"- **Rules Status:** `{result['rules_status']}` (`{result['version']}`)",
        f"- **Position State:** `{result['position']}` (stateless shareable view; personal ledger kept strictly local)",
        f"- **Packet SHA-256:** `{packet['sha256']}`",
        "",
        "| Series | Count | Target | Minimum | Consecutive | Missing Inside | Shortfall | Last Close (USDT) |",
        "|---|---:|---:|---:|---:|---:|---:|---:|",
    ]
    for name, h in packet["history"].items():
        vals = (h[k] for k in ["count", "target", "minimum", "consecutive", "missing_inside", "shortfall", "last_close"])
        parts.append("| " + name + " | " + " | ".join("Unavailable" if v is None else str(v) for v in vals) + " |")
    parts.append("")

    d = result["diagnostics"]
    if d is None:
        parts.extend([result["reason"], ""])
        return "\n".join(parts)

    yn = lambda b: "PASS" if b else "FAIL"
    trig = lambda b: "TRIGGERED" if b else "CLEAR"
    streak_txt = (
        f"{d['signal_streak_bars']}+ closed 4H bars"
        if d.get("signal_streak_capped")
        else f"{d['signal_streak_bars']} closed 4H bars"
    )
    g = d["gaps_usd"]
    parts.extend(
        [
            f"## Market Signal: `{d['market_signal_label']}` (`signal={d['market_signal']}` · streak: `{streak_txt}`)",
            "",
            "| Measure | Value (USDT) | Gap vs Close (USD) | Distance vs Close (%) |",
            "|---|---:|---:|---:|",
            f"| Last completed 4H close | {d['close']:,.2f} | — | — |",
            f"| Rolling VWAP90 (HLC3, BTC vol) | {d['vwap90_hlc3']:,.2f} | {g['close_minus_vwap90']:+,.2f} | {d['vs_vwap_pct']:+.3f}% |",
            f"| Upper entry (`VWAP + 0.50×ATR`) | {d['upper']:,.2f} | {g['close_minus_upper']:+,.2f} | {d['vs_upper_pct']:+.3f}% |",
            f"| Lower exit (`VWAP - 0.50×ATR`) | {d['lower']:,.2f} | {g['close_minus_lower']:+,.2f} | {d['vs_lower_pct']:+.3f}% |",
            f"| Daily EMA120 (shifted 1D bar-open) | {d['ema120']:,.2f} | {g['close_minus_ema120']:+,.2f} | {d['vs_ema_pct']:+.3f}% |",
            f"| Wilder ATR14 (`ewm adjust=False`) | {d['atr14']:,.2f} | buffer `±{d['buffer']:,.2f}` | {d['atr_percent']:.3f}% of close |",
            f"| 12-bar VWAP slope (48h) | {d['vwap_slope_12']:+,.2f} | {d['vwap_slope_direction']} | {d['vwap_slope_pct']:+.3f}% |",
            "",
            "## Strategy Filter Checks",
            "",
            f"- **Entry · Close > Daily EMA120:** `{yn(d['cond_close_gt_ema'])}` (`{g['close_minus_ema120']:+,.2f} USDT`)",
            f"- **Entry · Close > Upper (`VWAP + 0.50×ATR`):** `{yn(d['cond_close_gt_upper'])}` (`{g['close_minus_upper']:+,.2f} USDT`)",
            f"- **Entry · 12-bar VWAP slope > 0:** `{yn(d['cond_slope_pos'])}` (`{d['vwap_slope_12']:+,.2f} USDT`)",
            f"- **All Entry Conditions Met:** `{'YES' if d['entry_conditions_met'] else 'NO'}`",
            f"- **Exit · Close < Daily EMA120:** `{trig(d['cond_close_lt_ema'])}`",
            f"- **Exit · Close < Lower (`VWAP - 0.50×ATR`):** `{trig(d['cond_close_lt_lower'])}`",
            f"- **Any Exit Condition Met:** `{'YES' if d['exit_conditions_met'] else 'NO'}`",
        ]
    )
    if d["hypothetical_entry_stop_loss"] is not None:
        parts.append(
            f"- **Hypothetical entry stop (`close - 3.0×ATR`, NOT an active stop):** "
            f"`{d['hypothetical_entry_stop_loss']:,.2f} USDT` ({d['hypothetical_stop_distance_pct']:+.2f}%)"
        )
    else:
        parts.append("- **Hypothetical entry stop:** N/A (entry conditions not met)")

    parts.extend(
        [
            "",
            "## Recent 12 Closed 4H Bars (Trajectory)",
            "",
            "| Close (`UTC`) | Close (`SGT`) | Price | VWAP90 | Slope(12) | Upper | Lower | EMA120 | ATR14 | Signal |",
            "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|",
        ]
    )
    for rb in d.get("recent_bars", []):
        u_short = rb["close_utc"][5:16].replace("T", " ")
        s_short = rb["close_sgt"][5:16].replace("T", " ")
        parts.append(
            f"| {u_short} | {s_short} | {rb['close']:,.2f} | {rb['vwap90_hlc3']:,.2f} | "
            f"{rb['vwap_slope_12']:+,.2f} | {rb['upper']:,.2f} | {rb['lower']:,.2f} | "
            f"{rb['ema120']:,.2f} | {rb['atr14']:,.2f} | {rb['signal']:+d} |"
        )

    sec = d["secondary_diagnostics"]
    p_cfg = result["params"]
    parts.extend(
        [
            "",
            "## Parameters & Audit Alignment",
            "",
            f"- **Params:** `vwap_window={p_cfg['vwap_window']}`, `slope_window={p_cfg['slope_window']}`, "
            f"`macro_ema_days={p_cfg['macro_ema_days']}`, `atr_len={p_cfg['atr_len']}`, "
            f"`buffer_atr={p_cfg['buffer_atr']}`, `atr_sl_mult={p_cfg['atr_sl_mult']}`, "
            f"friction `0.10% fee + 0.05% slippage per side`",
            f"- **EMA120 daily ref candle:** `{d['daily_ref_open_utc']}` → `{d['daily_ref_close_utc']}` "
            f"(`{d['daily_ref_open_myt']}` → `{d['daily_ref_close_myt']} SGT`)",
            f"- **Alignment rule:** `daily_ema.shift(1).reindex(out.index, method='ffill')` (bar-open indexed)",
            f"- **Latest closed daily candle:** close `{d['latest_closed_daily_close_utc']}` (`{d['latest_closed_daily_close']:,.2f} USDT`)",
            "",
            "## Secondary Diagnostics (Zero Signal Influence)",
            "",
            f"- `quote_volume / btc_volume` VWAP90: `{sec['vwap90_quote_base']:,.2f}` USDT",
            f"- `close`-weighted VWAP90: `{sec['vwap90_close']:,.2f}` USDT",
            f"- SMA-seeded EMA120: `{sec['ema120_sma_seeded']:,.2f}` USDT",
            f"- SMA-seeded Wilder ATR14 (skip bar 0): `{sec['atr14_sma_seeded']:,.2f}` USDT",
            "",
            "## Operational Guardrails for AI Review",
            "",
            "- Read-only, unleveraged spot `BTCUSDT` mechanical filter only; no automated orders.",
            "- `position = UNKNOWN`: do not assume whether the user holds `BTC` or `USDT` until they state their local ledger.",
            "- Closed-bar 4H analysis only; scheduled workflows cannot provide continuous intrabar stop monitoring.",
            "- Use only `UTC` and `SGT (UTC+8)` timestamps when responding.",
            "- TTM Squeeze is archived; broader macro/order-flow/on-chain telemetry lives separately in `BTC-AI-Navigator`.",
        ]
    )
    return "\n".join(parts) + "\n"
