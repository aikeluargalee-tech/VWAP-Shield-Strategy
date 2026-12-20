# Verified Strategy Rules — VWAP Shield Strategy v1.0

**Rules Version:** `tier1_5_vwap_shield@1.0.0`  
**Status:** `VERIFIED` (matched verbatim against original source code, bar-by-bar parity tested across 12,894 historical 4H bars, and reconciled against historical backtest telemetry).  
**Scope:** Standalone unleveraged spot `BTCUSDT` on 4H closed UTC bars. TTM Squeeze remains archived.

---

## Authoritative Source References

| File (`ctc_backtest_lab/`) | Size (bytes) | SHA-256 |
| :--- | ---: | :--- |
| `strategies/tier1_5_vwap_shield.py` | 3,040 | `34295770506b289aebe5f20553f4616b99034e8244bad53e07d899555a2e474` |
| `strategies/_indicators.py` | 2,639 | `9692c3b8793e7cfa0b9704a57f608e804b47c89ddceb457a65e2f43cc18da22a` |
| `engine.py` | 12,973 | `5ea4160815cfc2ea578fac3582f11652a31bcb62e1e52a9aabcb7b03b70f164a` |
| `config.py` | 1,402 | `fd3156177fda79dff2d264b9913ae94e41a396eaf3eeb38f62ff9116f4e75251` |
| `results/tier1_5_vwap_shield_report.md` | 2,000 | `7f996391859ca0ca069f3fe0e3832f59ecb1bacd4e6cb9e29f23ee97e477ed08` |
| `results/tier1_5_vwap_shield_telemetry.json` | 4,394 | `666bc8db91bc305ac825ba4bd3cda64f13dde32c66f672e66bb86d6aa57771f3` |

---

## Exact Parameters

| Parameter | Value | Description |
| :--- | ---: | :--- |
| `vwap_window` | `90` | 90 completed 4H bars (15 days) |
| `slope_window` | `12` | 12 completed 4H bars (48 hours) |
| `macro_ema_days` | `120` | 120 completed UTC daily closes |
| `atr_len` | `14` | 14 completed 4H bars |
| `buffer_atr` | `0.50` | Symmetric `±0.50 × ATR14` hysteresis band |
| `atr_sl_mult` | `3.0` | Fixed entry-latched stop-loss multiplier |
| `fee_rate` | `0.001` | `0.10%` per side (`0.20%` round-trip fee) |
| `slippage_rate` | `0.0005` | `0.05%` per market fill (`0.10%` round-trip slippage) |

---

## Exact Formulas & Alignment

1. **Rolling VWAP90 (`compute.rolling_vwap_hlc3_series`):**
   - Typical price: `TP = (high + low + close) / 3.0`
   - Weighted by base BTC volume: `sum(TP * volume, 90) / sum(volume, 90)` (`min_periods=90`, zero denominator -> `None`)
2. **12-Bar VWAP Slope (`compute.vwap_slope_series`):**
   - `vwap_slope_12[t] = rolling_vwap[t] - rolling_vwap[t - 12]`
   - Required for **entry only** (`vwap_slope_12 > 0.0`).
3. **Wilder ATR14 (`compute.atr_wilder_ewm_series`):**
   - True Range bar 0 = `high - low`; bar `t >= 1` = `max(high - low, |high - prev_close|, |low - prev_close|)`
   - Smoothed with `ewm(alpha=1/14, adjust=False, min_periods=14)` (seeded from bar 0 TR, matching pandas).
4. **Daily EMA120 Macro Shield (`vwap_shield.align_macro_ema`):**
   - UTC daily closes (`resample("1D", label="left", closed="left").last()`)
   - Smoothed with `ewm(span=120, adjust=False, min_periods=120)` (seeded from first daily close, matching pandas).
   - **Bar-open alignment (exact):** `daily_ema.shift(1).reindex(out.index, method="ffill")`.
   - For a 4H bar opening on `day_open = (bar_open_s // 86400) * 86400`, it uses the latest completed daily candle with `daily_open_s <= day_open - 86400` (closing at or before `day_open`).
   - At the `00:00 UTC` (`08:00 MYT/SGT`) midnight close (4H bar `20:00–00:00 UTC`), it uses day `D-1`'s close (`00:00 UTC` 24 hours earlier). Day `D`'s close takes effect starting with the `00:00–04:00 UTC` bar (`08:00–12:00 MYT/SGT`). Every assessment displays the exact daily reference candle timestamp used.
5. **Validity Gate:**
   - All four series (`rolling_vwap`, `vwap_slope_12`, `atr14`, `macro_1d_ema`) must be non-null/finite.
6. **Entry Rule (`signal = 1`):**
   - `valid AND (close > macro_1d_ema) AND (close > rolling_vwap + 0.50 * atr14) AND (vwap_slope_12 > 0.0)`
7. **Exit Rule (`signal = -1`):**
   - `valid AND ((close < macro_1d_ema) OR (close < rolling_vwap - 0.50 * atr14))`
   - Precedence matches original source: `signal = -1` assigned on `exit_cond`, then `signal = 1` assigned on `enter_cond`.
8. **Stop-Loss & Re-Entry (`backtest.py`):**
   - `stop_loss = close - 3.0 * atr14` computed on `signal == 1` bars only (`None`/`NaN` otherwise).
   - **Fixed entry-latched stop:** Latched when entering BTC on `bar t+1 open` from `bar t`'s `stop_loss`. Not trailed.
   - **Intrabar execution:** On each bar `i`, checked after pending signal fills using `low <= active_sl`. Gap-down (`open <= active_sl`) fills at `open * (1 - slippage)`; otherwise fills at `active_sl * (1 - slippage)`, minus `0.10%` fee.
   - **No cooldown:** Because `signal == 1` is state-based, an intrabar stop on bar `t` where bar `t` close still satisfies `enter_cond` triggers re-entry at bar `t+1` open.
9. **Execution Timing:**
   - Signal computed on closed bar `t` executes at `bar t+1 open` (`fill_price = open * (1 + slippage)` for buy, `open * (1 - slippage)` for sell).

---

## Secondary Diagnostics (Zero Signal Influence)

Reported transparently in `report.json`, `report.md`, and the expandable dashboard section:
- `quote_volume / btc_volume` rolling VWAP90
- `close`-weighted rolling VWAP90
- SMA-seeded EMA120
- SMA-seeded Wilder ATR14 (skipping bar 0 TR)

---

## Privacy & Stateless Operations

- Shareable outputs and GitHub Actions artifacts always set `position = "UNKNOWN"` and omit personal holdings, entry prices, balances, and active stops.
- Hypothetical entry stops shown on `BUY_TRIGGER` bars are explicitly labeled **not active stops**.
- Local position tracking lives in gitignored `state/position_ledger.json` via `ledger.py` (`UNKNOWN`, `FLAT`, `LONG`).
- Closed-candle 4H analysis and scheduled GitHub runs cannot provide continuous intrabar stop monitoring.
