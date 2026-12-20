"""Generate one self-contained HTML view. No online calls or client-side trading."""

from __future__ import annotations

import html
import json
from datetime import datetime
from pathlib import Path
from string import Template

from vwap_shield import chart_points


def dump(x):
    return json.dumps(x, ensure_ascii=True, allow_nan=False, separators=(",", ":")).replace("<", "\\u003c")


def _badge(ok: bool, yes: str = "PASS", no: str = "FAIL", invert: bool = False) -> str:
    if invert:
        cls = "pill warn" if ok else "pill neutral"
        label = yes if ok else no
    else:
        cls = "pill pass" if ok else "pill fail"
        label = yes if ok else no
    return f'<span class="{cls}">{html.escape(label)}</span>'


def render(packet, report, text, mode):
    d = report["diagnostics"]
    if not d:
        return (
            '<!doctype html><meta charset="utf-8"><title>VWAP Shield Strategy v1.0</title>'
            '<h1>VWAP Shield Strategy v1.0</h1><h2>Data unavailable / warming up</h2>'
            '<pre style="white-space:pre-wrap">' + html.escape(text) + "</pre>"
        )
    template = Template(Path(__file__).with_name("dashboard.html").read_text(encoding="utf-8"))
    dt = lambda s: datetime.fromisoformat(s).strftime("%d %b %Y, %H:%M")
    fmt = lambda v: f"{v:,.2f}"

    ref_rows = [
        ("Rolling VWAP90", "HLC3 × BTC vol (90 × 4H)", d["vwap90_hlc3"], f"{d['vs_vwap_pct']:+.2f}%"),
        ("Upper Entry", "VWAP90 + 0.50 × ATR14", d["upper"], f"{d['vs_upper_pct']:+.2f}%"),
        ("Lower Exit", "VWAP90 − 0.50 × ATR14", d["lower"], f"{d['vs_lower_pct']:+.2f}%"),
        (
            "Daily EMA120",
            f"Shifted 1D bar close {dt(d['daily_ref_close_utc'])} UTC",
            d["ema120"],
            f"{d['vs_ema_pct']:+.2f}%",
        ),
    ]
    tbody = "".join(
        f"<tr><td>{html.escape(name)}<small>{html.escape(desc)}</small></td>"
        f"<td>{fmt(val)}</td><td>{html.escape(dist)}</td></tr>"
        for name, desc, val, dist in ref_rows
    )

    hyp_row = (
        f"<b>{fmt(d['hypothetical_entry_stop_loss'])} USDT</b> "
        f"<small style='display:inline'>({d['hypothetical_stop_distance_pct']:+.2f}% · NOT an active stop)</small>"
        if d["hypothetical_entry_stop_loss"] is not None
        else '<span class="muted">N/A (entry not triggered)</span>'
    )

    cond_rows = (
        f'<tr><td>Entry · Close &gt; Daily EMA120<small>{fmt(d["close"])} vs {fmt(d["ema120"])}</small></td>'
        f'<td>{_badge(d["cond_close_gt_ema"])}</td></tr>'
        f'<tr><td>Entry · Close &gt; Upper Threshold<small>{fmt(d["close"])} vs {fmt(d["upper"])}</small></td>'
        f'<td>{_badge(d["cond_close_gt_upper"])}</td></tr>'
        f'<tr><td>Entry · 12-Bar VWAP Slope &gt; 0<small>{d["vwap_slope_12"]:+,.2f} USDT ({d["vwap_slope_direction"]}, {d["vwap_slope_pct"]:+.3f}%)</small></td>'
        f'<td>{_badge(d["cond_slope_pos"])}</td></tr>'
        f'<tr><td>Exit · Close &lt; Daily EMA120<small>{fmt(d["close"])} vs {fmt(d["ema120"])}</small></td>'
        f'<td>{_badge(d["cond_close_lt_ema"], yes="TRIGGERED", no="CLEAR", invert=True)}</td></tr>'
        f'<tr><td>Exit · Close &lt; Lower Threshold<small>{fmt(d["close"])} vs {fmt(d["lower"])}</small></td>'
        f'<td>{_badge(d["cond_close_lt_lower"], yes="TRIGGERED", no="CLEAR", invert=True)}</td></tr>'
        f'<tr><td>Hypothetical Entry Stop<small>close − 3.0 × ATR14 (fixed if entered)</small></td>'
        f'<td>{hyp_row}</td></tr>'
    )

    sig = d["market_signal"]
    if sig == 1:
        sig_cls, sig_text = "sig buy", "BUY TRIGGER (NEXT BAR OPEN)"
    elif sig == -1:
        sig_cls, sig_text = "sig exit", "EXIT TRIGGER (NEXT BAR OPEN)"
    else:
        sig_cls, sig_text = "sig wait", "NEUTRAL (NO TRIGGER)"

    is_replay = "replay" in mode.lower()
    mode_cls = "mode-replay" if is_replay else "mode-live"
    sec = d["secondary_diagnostics"]
    series = chart_points(packet)

    return template.substitute(
        mode=html.escape(mode),
        mode_cls=mode_cls,
        pack_label=html.escape(report.get("pack_label", "REPLAY")),
        rules_status=html.escape(report["rules_status"]),
        version=html.escape(report["version"]),
        position=html.escape(report["position"]),
        sig_cls=sig_cls,
        sig_text=html.escape(sig_text),
        streak=html.escape(
            f"{d['signal_streak_bars']}+ bars"
            if d.get("signal_streak_capped")
            else f"{d['signal_streak_bars']} bars"
        ),
        close=fmt(d["close"]),
        asof=dt(packet["assessed_close_utc"]),
        sgt=dt(report.get("assessed_close_sgt", packet["assessed_close_myt"])),
        collected_utc=dt(packet["observed_utc"]),
        collected_sgt=dt(report.get("observed_sgt", packet["observed_utc"])),
        ref_utc=dt(d["daily_ref_close_utc"]),
        ref_sgt=dt(d["daily_ref_close_myt"]),
        latest_d_utc=dt(d["latest_closed_daily_close_utc"]),
        latest_d_close=fmt(d["latest_closed_daily_close"]),
        n4=packet["history"]["4h"]["count"],
        nd=packet["history"]["1d"]["count"],
        matches=packet["matched_days"],
        lag=packet["lag_seconds"],
        count=len(series),
        state=html.escape(packet["data_status"]),
        rows=tbody,
        cond_rows=cond_rows,
        atr=fmt(d["atr14"]),
        pct=f"{d['atr_percent']:.2f}",
        buffer=fmt(d["buffer"]),
        slope=f"{d['vwap_slope_12']:+,.2f}",
        slope_dir=html.escape(d["vwap_slope_direction"]),
        sec_qb=fmt(sec["vwap90_quote_base"]),
        sec_cl=fmt(sec["vwap90_close"]),
        sec_ema=fmt(sec["ema120_sma_seeded"]),
        sec_atr=fmt(sec["atr14_sma_seeded"]),
        source_sha=html.escape(packet["sha256"]),
        data=dump(series),
        packet=dump(json.dumps(packet, allow_nan=False) + "\n"),
        plain=dump(text),
    )
