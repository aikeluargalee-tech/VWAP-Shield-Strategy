"""Pure-Python spot-only execution simulator matching ctc_backtest_lab/engine.py verbatim."""

from __future__ import annotations

import math
from dataclasses import dataclass
from typing import Any, Dict, List, Optional, Sequence

import vwap_shield
from sources import iso


@dataclass(frozen=True)
class Trade:
    entry_time: int
    exit_time: int
    entry_price: float
    exit_price: float
    net_pnl_pct: float
    net_pnl_usdt: float
    holding_bars: int
    exit_reason: str
    fees_paid_usdt: float

    def to_dict(self) -> Dict[str, Any]:
        return {
            "entry_time_utc": iso(self.entry_time),
            "exit_time_utc": iso(self.exit_time),
            "entry_price": self.entry_price,
            "exit_price": self.exit_price,
            "net_pnl_pct": self.net_pnl_pct,
            "net_pnl_usdt": self.net_pnl_usdt,
            "holding_bars": self.holding_bars,
            "exit_reason": self.exit_reason,
            "fees_paid_usdt": self.fees_paid_usdt,
        }


def _valid_price(val: Any) -> Optional[float]:
    if val is None:
        return None
    f = float(val)
    if math.isnan(f) or math.isinf(f) or f <= 0.0:
        return None
    return f


def run_backtest(
    four_h_bars: Sequence[Sequence[float]],
    daily_bars: Sequence[Sequence[float]],
    initial_capital_usdt: float = 10000.0,
    initial_btc_alloc: float = 0.5,
    fee_rate: float = 0.001,
    slippage_rate: float = 0.0005,
    params: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    """Run deterministic 4-state bidirectional spot backtest matching engine.py line by line."""
    signal_rows = vwap_shield.generate_signal_rows(four_h_bars, daily_bars, params=params)
    n = len(signal_rows)
    if n == 0:
        raise ValueError("Empty bar sequence.")

    open_0 = float(signal_rows[0]["open"])
    btc_start_usdt = initial_capital_usdt * initial_btc_alloc
    cash_usdt = initial_capital_usdt - btc_start_usdt
    btc_qty = btc_start_usdt / open_0 if btc_start_usdt > 0.0 else 0.0

    entry_time: Optional[int] = int(signal_rows[0]["open_unix_s"]) if btc_qty > 0.0 else None
    entry_bar_idx: int = 0 if btc_qty > 0.0 else -1
    entry_price: float = open_0 if btc_qty > 0.0 else 0.0
    entry_capital_usdt: float = btc_start_usdt if btc_qty > 0.0 else 0.0
    entry_fee_usdt: float = 0.0
    active_sl: Optional[float] = None

    prev_signal = 0
    prev_sl: Optional[float] = None

    trades: List[Trade] = []
    equity_curve: List[Dict[str, Any]] = []
    exposed_bars = 0
    total_fees = 0.0

    for i, row in enumerate(signal_rows):
        ts = int(row["open_unix_s"])
        o_i = float(row["open"])
        l_i = float(row["low"])
        c_i = float(row["close"])
        bar_fee = 0.0

        # 1. Execute pending signal from bar (i - 1) close at bar i open
        if i > 0:
            if prev_signal == 1 and cash_usdt > 0.0:
                fill_price = o_i * (1.0 + slippage_rate)
                converted_usdt = cash_usdt
                fee = converted_usdt * fee_rate
                bought_btc = (converted_usdt - fee) / fill_price

                if btc_qty > 0.0:
                    new_qty = btc_qty + bought_btc
                    entry_price = (btc_qty * entry_price + bought_btc * fill_price) / new_qty
                    btc_qty = new_qty
                    entry_capital_usdt += converted_usdt
                    entry_fee_usdt += fee
                else:
                    btc_qty = bought_btc
                    entry_capital_usdt = converted_usdt
                    entry_fee_usdt = fee
                    entry_price = fill_price
                    entry_time = ts
                    entry_bar_idx = i

                cash_usdt = 0.0
                bar_fee += fee
                active_sl = prev_sl

            elif prev_signal == -1 and btc_qty > 0.0:
                fill_price = o_i * (1.0 - slippage_rate)
                gross = btc_qty * fill_price
                exit_fee = gross * fee_rate
                net_proceeds = gross - exit_fee
                net_pnl_usdt = net_proceeds - entry_capital_usdt
                net_pnl_pct = (net_proceeds / entry_capital_usdt - 1.0) * 100.0 if entry_capital_usdt > 0.0 else 0.0

                trades.append(
                    Trade(
                        entry_time=entry_time,  # type: ignore[arg-type]
                        exit_time=ts,
                        entry_price=entry_price,
                        exit_price=fill_price,
                        net_pnl_pct=net_pnl_pct,
                        net_pnl_usdt=net_pnl_usdt,
                        holding_bars=i - entry_bar_idx,
                        exit_reason="signal",
                        fees_paid_usdt=entry_fee_usdt + exit_fee,
                    )
                )

                cash_usdt += net_proceeds
                btc_qty = 0.0
                entry_time = None
                entry_bar_idx = -1
                entry_price = 0.0
                entry_capital_usdt = 0.0
                entry_fee_usdt = 0.0
                bar_fee += exit_fee
                active_sl = None

            elif btc_qty > 0.0 and prev_signal == 0:
                if prev_sl is not None:
                    active_sl = prev_sl

        # 2. Conservative intrabar stop-loss evaluation on bar i
        if btc_qty > 0.0 and active_sl is not None and l_i <= active_sl:
            raw_exit = o_i if o_i <= active_sl else active_sl
            fill_price = raw_exit * (1.0 - slippage_rate)
            gross = btc_qty * fill_price
            exit_fee = gross * fee_rate
            net_proceeds = gross - exit_fee
            net_pnl_usdt = net_proceeds - entry_capital_usdt
            net_pnl_pct = (net_proceeds / entry_capital_usdt - 1.0) * 100.0 if entry_capital_usdt > 0.0 else 0.0

            trades.append(
                Trade(
                    entry_time=entry_time,  # type: ignore[arg-type]
                    exit_time=ts,
                    entry_price=entry_price,
                    exit_price=fill_price,
                    net_pnl_pct=net_pnl_pct,
                    net_pnl_usdt=net_pnl_usdt,
                    holding_bars=(i - entry_bar_idx) + 1,
                    exit_reason="stop_loss",
                    fees_paid_usdt=entry_fee_usdt + exit_fee,
                )
            )

            cash_usdt += net_proceeds
            btc_qty = 0.0
            entry_time = None
            entry_bar_idx = -1
            entry_price = 0.0
            entry_capital_usdt = 0.0
            entry_fee_usdt = 0.0
            bar_fee += exit_fee
            active_sl = None

        # 3. Mark-to-market at bar i close
        btc_val = btc_qty * c_i
        total_eq = cash_usdt + btc_val
        btc_weight = (btc_val / total_eq) if total_eq > 0.0 else 0.0
        in_pos = btc_qty > 0.0
        if in_pos:
            exposed_bars += 1
        total_fees += bar_fee
        equity_curve.append(
            {
                "open_unix_s": ts,
                "close": c_i,
                "equity_usdt": total_eq,
                "cash_usdt": cash_usdt,
                "btc_qty": btc_qty,
                "btc_weight": btc_weight,
                "in_position": in_pos,
                "signal": int(row["signal"]),
                "active_sl": active_sl,
            }
        )

        # 4. Record bar i close signal for bar i + 1 open execution
        prev_signal = int(row["signal"])
        prev_sl = _valid_price(row["stop_loss"])

    final_eq = equity_curve[-1]["equity_usdt"]
    net_ret = (final_eq / initial_capital_usdt - 1.0) * 100.0
    bh_ret = (float(signal_rows[-1]["close"]) / open_0 - 1.0) * 100.0

    peak = equity_curve[0]["equity_usdt"]
    max_dd = 0.0
    for pt in equity_curve:
        if pt["equity_usdt"] > peak:
            peak = pt["equity_usdt"]
        dd = (pt["equity_usdt"] / peak - 1.0) * 100.0
        if dd < max_dd:
            max_dd = dd

    wins = [t.net_pnl_pct for t in trades if t.net_pnl_pct > 0.0]
    losses = [t.net_pnl_pct for t in trades if t.net_pnl_pct <= 0.0]
    win_rate = (len(wins) / len(trades) * 100.0) if trades else 0.0
    avg_win = (sum(wins) / len(wins)) if wins else 0.0
    avg_loss = (sum(losses) / len(losses)) if losses else 0.0
    sl_exits = sum(1 for t in trades if t.exit_reason == "stop_loss")
    sig_exits = sum(1 for t in trades if t.exit_reason == "signal")

    avg_btc_weight_pct = (sum(pt["btc_weight"] for pt in equity_curve) / n) * 100.0
    return {
        "initial_capital_usdt": initial_capital_usdt,
        "initial_btc_alloc": initial_btc_alloc,
        "final_equity_usdt": final_eq,
        "net_return_pct": net_ret,
        "buy_and_hold_return_pct": bh_ret,
        "max_drawdown_pct": max_dd,
        "exposure_pct": avg_btc_weight_pct,
        "bars_in_position_pct": (exposed_bars / n) * 100.0,
        "total_trades": len(trades),
        "win_rate_pct": win_rate,
        "avg_win_pct": avg_win,
        "avg_loss_pct": avg_loss,
        "stop_loss_exits": sl_exits,
        "signal_exits": sig_exits,
        "total_fees_usdt": total_fees,
        "trades": trades,
        "equity_curve": equity_curve,
        "signal_rows": signal_rows,
    }
