#!/usr/bin/env python3
"""Run the read-only VWAP Shield Strategy v1.0 on fresh candles or a verified local snapshot."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from html import escape
from pathlib import Path

import dashboard
import pack
import sources
import store
import vwap_shield

ROOT = Path(__file__).resolve().parent


def publish(directory: Path, files: dict) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=directory) as tmp:
        for name, body in files.items():
            (Path(tmp) / name).write_text(body, encoding="utf-8")
        for name in files:
            os.replace(Path(tmp) / name, directory / name)


def encode(value) -> str:
    return json.dumps(value, sort_keys=True, allow_nan=False, indent=2) + "\n"


def resolve_pack_label(replay: Path | None, root: Path, assessed_close_utc: str) -> str:
    if replay is not None:
        return "REPLAY"
    gh_num = os.environ.get("GITHUB_RUN_NUMBER", "").strip()
    if gh_num.isdigit():
        return f"PACK #{int(gh_num)}"
    db_path = root / "state" / "vwap_shield.db"
    count = 1
    if db_path.exists():
        import sqlite3
        from contextlib import closing
        try:
            with closing(sqlite3.connect(db_path, timeout=5)) as db:
                row = db.execute("SELECT COUNT(DISTINCT bar_end) FROM evaluations").fetchone()
                exists = db.execute(
                    "SELECT 1 FROM evaluations WHERE bar_end = ? LIMIT 1",
                    (assessed_close_utc,),
                ).fetchone()
                if row and row[0] is not None:
                    count = int(row[0]) + (0 if exists else 1)
        except sqlite3.Error:
            count = 1
    return f"LOCAL #{count}"


def execute(replay: Path | None = None, root: Path = ROOT):
    if replay is None:
        p = pack.build(*sources.collect())
        mode = "Binance snapshot"
    else:
        p = pack.verify(json.loads(Path(replay).read_text(encoding="utf-8")))
        mode = "Historical replay"
    pack_label = resolve_pack_label(replay, root, p["assessed_close_utc"])
    result = vwap_shield.evaluate(p, pack_label=pack_label)
    result["mode"] = mode
    text = vwap_shield.describe(p, result, mode)
    page = dashboard.render(p, result, text, mode)
    if replay is None:
        store.save(root / "state", p, result["version"], encode(result))
    destination = root / "output" / ("snapshot" if replay is None else "replay")
    publish(
        destination,
        {
            "packet.json": json.dumps(p, allow_nan=False) + "\n",
            "data.md": pack.describe(p),
            "report.json": encode(result),
            "report.md": text,
            "index.html": page,
        },
    )
    return p, destination


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--replay",
        type=Path,
        metavar="PACKET",
        help="Reproduce a historical packet offline",
    )
    args = parser.parse_args()
    destination = ROOT / "output" / ("snapshot" if args.replay is None else "replay")
    try:
        packet, _ = execute(args.replay)
    except Exception as exc:
        # Never present an earlier successful report as a fresh run.
        msg = f"Data unavailable. No evaluation. {type(exc).__name__}: {exc}"
        publish(
            destination,
            {
                "index.html": '<!doctype html><meta charset="utf-8"><h1>VWAP Shield Strategy v1.0</h1><p>'
                + escape(msg)
                + "</p>",
                "report.md": msg + "\n",
                "report.json": encode(
                    {
                        "data_status": "ERROR",
                        "rules_status": vwap_shield.RULES_STATUS,
                        "verified_signal": None,
                        "position": "UNKNOWN",
                        "reason": msg,
                    }
                ),
                "data.md": msg + "\n",
            },
        )
        prior = destination / "packet.json"
        if prior.exists():
            prior.unlink()
        print(msg, file=sys.stderr)
        return 1
    result = json.loads((destination / "report.json").read_text(encoding="utf-8"))
    sig = result["verified_signal"]
    print(
        f"{pack.TITLE} | data {packet['data_status']} | rules {result['rules_status']} "
        f"| position {result['position']} | signal {sig}"
    )
    print(destination / "index.html")
    return 0 if packet["data_status"] == "READY" else 2


if __name__ == "__main__":
    raise SystemExit(main())
