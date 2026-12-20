# Project Origin

**Product:** VWAP Shield Strategy v1.0  
**Target private repository (pending review):** `aikeluargalee-tech/VWAP-Shield-Strategy`  
**Upstream runtime dependency:** None (standalone repository; zero remotes configured).

## Source Foundation (Phase 1)

One-time read-only archive of the five core Python modules from `https://github.com/aikeluargalee-tech/BTC-AI-Navigator.git`:

- **Pinned commit:** `4541e19dc3ccb7e9481f7c7963978add8a659bc7` (`PACK 77`)
- **Verified tree:** `2b5f2b04d224639bb436173d23893160ab0393b7`
- **Version marker verified:** `pack.py:18` (`PACK_VERSION = "navigator v1.3"`), `run.py:28` (`PROMPT_VERSION = "navigator v1.3"`)
- **Archived files:** `compute.py`, `pack.py`, `run.py`, `sources.py`, `store.py`
- **Excluded:** Navigator workflows, credentials, private prompts, `navigator.db`, dashboard assets/videos, reports, and unrelated feeds.

The original `BTC-AI-Navigator` repository and local checkout remain completely untouched.

## Authoritative Strategy Source References

Strategy rules for Phase 3 are matched verbatim against the original backtest lab (`ctc_backtest_lab/`):

- `strategies/tier1_5_vwap_shield.py`
- `strategies/_indicators.py`
- `engine.py`
- `config.py`
- `results/tier1_5_vwap_shield_report.md` & `results/tier1_5_vwap_shield_telemetry.json`

Exact SHA-256 checksums and rule-by-rule verification live in `RULES.md`.
