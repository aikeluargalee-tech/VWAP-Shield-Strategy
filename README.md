# VWAP Shield Strategy v1.0

An independent, read-only, zero-dependency Python companion for **Binance Spot `BTCUSDT`** implementing the verified standalone **4H Rolling VWAP Shield** (`tier1_5_vwap_shield@1.0.0`).

- **Spot only:** No leverage, no shorts, no derivatives.
- **Read-only:** No exchange trading keys, no automated order execution, no AI API required.
- **Isolated:** Zero runtime dependency on `BTC-AI-Navigator v1.3` (see [ORIGIN.md](ORIGIN.md)). TTM Squeeze stays archived.
- **Stateless public outputs:** Shareable reports and GitHub Actions artifacts always use `position = UNKNOWN`. Personal balances and active stops stay strictly local in gitignored `state/position_ledger.json`.
- **Rules & verification:** See [RULES.md](RULES.md).

## Requirements

- Python `3.11+` (100% standard library — zero `pip install` required).

## Quick Commands

```sh
# Run the full automated test suite (data integrity, indicators, rules, parity, ledger)
python -m unittest discover -s tests -v

# Offline deterministic replay of the pinned historical snapshot (writes output/replay/, never touches state/)
python run.py --replay examples/candles.json

# Fresh public read from data-api.binance.vision (updates state/vwap_shield.db and output/snapshot/)
python run.py
```

## Outputs

Each run atomically publishes five files:
- `packet.json` — self-contained raw 800× `4h` + 500× `1d` closed UTC candle packet with canonical SHA-256 checksum
- `data.md` — concise data-quality summary
- `report.json` — structured assessment, verified condition checks, daily reference alignment, and secondary diagnostics
- `report.md` — copyable Markdown report for AI or human review
- `index.html` — self-contained mobile/desktop dashboard (interactive SVG chart, Download packet, Copy report)

## Schedule & Timezones

The GitHub Actions workflow (`.github/workflows/shield.yml`) is **manual-only** (`workflow_dispatch`) pending review. The planned cron (currently commented out) is `7 0,4,8,12,16,20 * * *` (`UTC`), i.e.:

| UTC Close | MYT / SGT (`UTC+8`) | Scheduled Run (`UTC` / `MYT`) |
| :--- | :--- | :--- |
| `00:00` | `08:00` | `00:07 UTC` / `08:07 MYT` |
| `04:00` | `12:00` | `04:07 UTC` / `12:07 MYT` |
| `08:00` | `16:00` | `08:07 UTC` / `16:07 MYT` |
| `12:00` | `20:00` | `12:07 UTC` / `20:07 MYT` |
| `16:00` | `00:00` next day | `16:07 UTC` / `00:07 MYT` |
| `20:00` | `04:00` next day | `20:07 UTC` / `04:07 MYT` |

A scheduled 4H workflow evaluates closed candles only and **cannot** provide continuous intrabar stop monitoring.

## Rollback

Development is split into three independent commits on `main`:
1. Phase 1 — Isolate foundation from pinned `BTC-AI-Navigator v1.3` (`4541e19dc`)
2. Phase 2 — Upgrade candle data packet (`800` 4H / `500` 1D), integrity checks, and SQLite store
3. Phase 3 — Verified VWAP Shield engine, backtester, local ledger, dashboard, docs, and tests

Inspect with `git log --oneline` or revert any stage independently with `git revert <commit>`.
