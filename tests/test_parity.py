import tempfile
import unittest
from pathlib import Path

import backtest
import compute
import ledger
import vwap_shield
from sources import DAY, FOUR


def _make_bars(count: int, start_ts: int, step: int, price_fn):
    bars = []
    for i in range(count):
        ts = start_ts + i * step
        o, h, l, c, v = price_fn(i)
        q = ((h + l + c) / 3.0) * v
        bars.append([ts, float(o), float(h), float(l), float(c), float(v), float(q)])
    return bars


class ParityAndExecutionTests(unittest.TestCase):
    def test_ewm_ema_seeds_from_bar_zero(self):
        vals = [100.0, 102.0, 101.0, 105.0]
        res = compute.ema_ewm_series(vals, 3)
        self.assertEqual(res[:2], [None, None])
        alpha = 2.0 / 4.0
        e0 = 100.0
        e1 = alpha * 102.0 + (1.0 - alpha) * e0
        e2 = alpha * 101.0 + (1.0 - alpha) * e1
        e3 = alpha * 105.0 + (1.0 - alpha) * e2
        self.assertAlmostEqual(res[2], e2, places=12)
        self.assertAlmostEqual(res[3], e3, places=12)

    def test_slope_filter_blocks_entry_when_falling(self):
        # Construct bars where close > EMA120 and close > upper, except VWAP slope is <= 0
        start = 1700006400  # UTC midnight
        daily = _make_bars(150, start, DAY, lambda i: (100, 101, 99, 100, 1000))
        four_h = []
        n = 900
        for i in range(n):
            ts = start + i * FOUR
            if i < 810:
                p = 200.0
            elif i < n - 1:
                p = 150.0  # pulls rolling VWAP downward so slope < 0
            else:
                p = 250.0  # spikes well above VWAP + 0.5*ATR and EMA120
            four_h.append([ts, p, p + 1.0, p - 1.0, p, 100.0, p * 100.0])
        # Update daily closes to keep EMA120 low
        days = []
        for d in range(n // 6):
            ts = start + d * DAY
            days.append([ts, 100.0, 101.0, 99.0, 100.0, 600.0, 60000.0])
        lv = vwap_shield.levels(four_h, days)
        self.assertTrue(lv["cond_close_gt_ema"])
        self.assertTrue(lv["cond_close_gt_upper"])
        self.assertFalse(lv["cond_slope_pos"])
        self.assertFalse(lv["entry_conditions_met"])
        self.assertEqual(lv["market_signal"], 0)
        self.assertIsNone(lv["hypothetical_entry_stop_loss"])

    def test_fixed_latched_stop_gap_down_and_no_cooldown_reentry(self):
        # Build rising trend so entry fires, then an intrabar gap-down SL bar whose close recovers
        start = 1700006400  # UTC midnight
        n_bars = 840  # 140 days
        four_h = []
        for i in range(n_bars):
            ts = start + i * FOUR
            base = 100.0 + i * 0.25
            four_h.append([ts, base, base + 1.0, base - 1.0, base, 100.0, base * 100.0])
        # Trigger a sharp intrabar gap-down bar well below the entry-latched SL (~274) while closing high
        wick_idx = 820
        prev_c = four_h[wick_idx - 1][4]
        four_h[wick_idx] = [
            start + wick_idx * FOUR,
            prev_c - 40.0,  # gap-down open strictly below entry-latched SL
            prev_c + 2.0,
            prev_c - 45.0,
            prev_c + 1.0,   # close recovers so enter_cond stays True -> immediate re-entry
            500.0,
            (prev_c - 10.0) * 500.0,
        ]
        # Aggregate exact daily bars
        days = []
        for d in range(n_bars // 6):
            grp = four_h[d * 6 : (d + 1) * 6]
            days.append(
                [
                    grp[0][0],
                    grp[0][1],
                    max(r[2] for r in grp),
                    min(r[3] for r in grp),
                    grp[-1][4],
                    sum(r[5] for r in grp),
                    sum(r[6] for r in grp),
                ]
            )
        res = backtest.run_backtest(four_h, days, initial_btc_alloc=0.0, fee_rate=0.001, slippage_rate=0.0005)
        sl_trades = [t for t in res["trades"] if t.exit_reason == "stop_loss"]
        self.assertGreaterEqual(len(sl_trades), 1)
        # Verify gap-down filled at bar open minus slippage
        sl_t = sl_trades[0]
        self.assertEqual(sl_t.exit_time, four_h[wick_idx][0])
        self.assertAlmostEqual(sl_t.exit_price, four_h[wick_idx][1] * (1.0 - 0.0005), places=8)
        # Verify next-bar re-entry with no cooldown
        idx = res["trades"].index(sl_t)
        if idx + 1 < len(res["trades"]):
            next_t = res["trades"][idx + 1]
            self.assertEqual(next_t.entry_time, four_h[wick_idx + 1][0])

    def test_private_ledger_states(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "position_ledger.json"
            self.assertEqual(ledger.load_ledger(path)["state"], "UNKNOWN")
            base_eval = {
                "data_status": "READY",
                "rules_status": "VERIFIED",
                "diagnostics": {
                    "entry_conditions_met": True,
                    "exit_conditions_met": False,
                    "cond_close_lt_ema": False,
                    "cond_close_lt_lower": False,
                    "hypothetical_entry_stop_loss": 40000.0,
                },
            }
            self.assertEqual(ledger.assess_position_action(base_eval, ledger.empty_ledger())["action"], "POSITION_REQUIRED")
            flat = dict(ledger.empty_ledger(), state="FLAT")
            ledger.save_ledger(flat, path)
            self.assertEqual(ledger.assess_position_action(base_eval, ledger.load_ledger(path))["action"], "ENTRY_CANDIDATE")
            bad_long = dict(ledger.empty_ledger(), state="LONG")
            self.assertEqual(ledger.assess_position_action(base_eval, bad_long)["action"], "POSITION_REQUIRED")
            good_long = dict(ledger.empty_ledger(), state="LONG", entry_price=42000.0, active_stop_loss=39500.0)
            self.assertEqual(ledger.assess_position_action(base_eval, good_long)["action"], "HOLD_BTC")
