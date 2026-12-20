"""Local-only private position ledger.

Never commit position_ledger.json or upload it to GitHub Actions / shareable reports.
Supports UNKNOWN, FLAT (USDT), and LONG (BTC) states with entry-latched stop tracking.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any, Dict, Optional

VALID_STATES = ("UNKNOWN", "FLAT", "LONG")
DEFAULT_LEDGER_PATH = Path(__file__).resolve().parent / "state" / "position_ledger.json"


def empty_ledger() -> Dict[str, Any]:
    return {
        "state": "UNKNOWN",
        "btc_qty": None,
        "usdt_balance": None,
        "entry_time_utc": None,
        "entry_price": None,
        "active_stop_loss": None,
        "last_assessed_close_utc": None,
        "last_signal": None,
        "notes": "Local private ledger only. Never share or commit.",
    }


def load_ledger(path: Path = DEFAULT_LEDGER_PATH) -> Dict[str, Any]:
    if not path.exists():
        return empty_ledger()
    data = json.loads(path.read_text(encoding="utf-8"))
    state = data.get("state", "UNKNOWN")
    if state not in VALID_STATES:
        raise ValueError(f"Invalid ledger state: {state!r}")
    return data


def save_ledger(data: Dict[str, Any], path: Path = DEFAULT_LEDGER_PATH) -> Path:
    state = data.get("state", "UNKNOWN")
    if state not in VALID_STATES:
        raise ValueError(f"Invalid ledger state: {state!r}")
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return path


def assess_position_action(
    evaluation: Dict[str, Any],
    ledger: Dict[str, Any],
) -> Dict[str, Any]:
    """Combine a verified stateless market evaluation with a private local ledger."""
    state = ledger.get("state", "UNKNOWN")
    if state not in VALID_STATES:
        raise ValueError(f"Invalid ledger state: {state!r}")
    if evaluation.get("data_status") != "READY" or evaluation.get("rules_status") != "VERIFIED":
        return {"position_state": state, "action": "DATA_OR_RULES_UNREADY", "detail": evaluation.get("reason")}
    diag = evaluation["diagnostics"]
    if state == "UNKNOWN":
        return {
            "position_state": "UNKNOWN",
            "action": "POSITION_REQUIRED",
            "detail": "Set local ledger state to FLAT or LONG (with entry price and active stop) before acting.",
        }
    if state == "FLAT":
        if diag["entry_conditions_met"]:
            return {
                "position_state": "FLAT",
                "action": "ENTRY_CANDIDATE",
                "detail": (
                    f"All 3 entry rules passed on bar close. Strategy executes next bar open. "
                    f"Hypothetical entry-latched stop: {diag['hypothetical_entry_stop_loss']:,.2f} USDT."
                ),
            }
        return {
            "position_state": "FLAT",
            "action": "WAIT_IN_USDT",
            "detail": "One or more entry conditions failed on the closed 4H bar.",
        }
    # LONG
    active_sl: Optional[float] = ledger.get("active_stop_loss")
    if active_sl is None or ledger.get("entry_price") is None:
        return {
            "position_state": "LONG",
            "action": "POSITION_REQUIRED",
            "detail": "LONG state requires recorded entry_price and active_stop_loss in the local ledger.",
        }
    if diag["exit_conditions_met"]:
        return {
            "position_state": "LONG",
            "action": "EXIT_CANDIDATE",
            "detail": (
                f"Closed-bar exit condition triggered "
                f"(EMA breach={diag['cond_close_lt_ema']}, lower band breach={diag['cond_close_lt_lower']}). "
                f"Active latched stop remains {active_sl:,.2f} USDT until exited."
            ),
        }
    return {
        "position_state": "LONG",
        "action": "HOLD_BTC",
        "detail": (
            f"No closed-bar exit triggered. Active entry-latched stop: {active_sl:,.2f} USDT "
            f"(requires separate intrabar monitoring)."
        ),
    }
