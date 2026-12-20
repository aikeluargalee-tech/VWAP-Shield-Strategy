#!/usr/bin/env python3
"""BTC AI Navigator standalone build runner.

Collects all free verified BTC market feeds directly, stores closed UTC bars
and historical series in navigator.db, composes the neutral data pack, and
appends the fixed BTC AI Trading Navigator v1.3 prompt at the bottom.

Usage:
    python run.py              # collect live data + write pack.md and pack.json
    python run.py --rebuild    # rebuild pack.md from existing navigator.db (no network)
"""
import json
import pathlib
import sys
import time
from concurrent.futures import ThreadPoolExecutor

ROOT = pathlib.Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

import pack  # noqa: E402
import sources  # noqa: E402
import store  # noqa: E402

PROMPT_FILE = ROOT / "prompts" / "btc-ai-trading-navigator-v1.3.md"
QUICK_PROMPT_FILE = ROOT / "prompts" / "btc-ai-trading-navigator-quick-v1.0.md"
VAULT_PROMPT_FILE = ROOT / "prompts" / "btc-2027-vault-v2.0.md"
PROMPT_VERSION = "navigator v1.3"
DB_PATH = ROOT / "navigator.db"


def collect_all(con):
    """Run all independent collectors; store writes happen cleanly on main thread or per-connection."""
    # Network-heavy stateless or per-call collectors run safely in parallel with separate connections
    def _run(fn):
        c = store.connect(str(DB_PATH))
        try:
            return fn(c)
        finally:
            c.close()

    tasks = [
        ("klines-1D", lambda c: sources.klines_with_failover(c, "1Dutc")),
        ("klines-4H", lambda c: sources.klines_with_failover(c, "4H")),
        ("klines-1H", lambda c: sources.klines_with_failover(c, "1H")),
        ("coinbase-1H", lambda c: sources.coinbase_klines(c, 3600, "1H", 300)),
        ("live-spot", sources.live_spot_venues),
        ("order-books", sources.order_books),
        ("okx-derivs", sources.okx_derivs),
        ("deribit-derivs", sources.deribit_derivs),
        ("cmc", sources.cmc_derivs_and_etf),
        ("coinmetrics", sources.coinmetrics),
        ("algoros-sopr", sources.algoros_sopr),
        ("kote", sources.kote_onchain),
        ("defillama", sources.defillama_stablecoins),
        ("yahoo-macro", sources.yahoo_macro),
        ("fred", sources.fred_macro),
        ("usd-calendar", sources.usd_calendar),
        ("fear-greed", sources.fear_greed),
    ]

    results = {}
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = {name: pool.submit(_run, fn) for name, fn in tasks}
        for name, fut in futs.items():
            res = fut.result()
            results[name] = res
            tag = "OK  " if res.ok else "FAIL"
            note = f" ({res.note})" if res.note else ""
            print(f"  [{tag}] {name:16s} rows={res.rows:<4d}{note}", file=sys.stderr)

    extras = {}
    for k in ("live-spot", "order-books", "okx-derivs", "deribit-derivs", "cmc", "algoros-sopr", "kote", "yahoo-macro", "usd-calendar", "fear-greed"):
        r = results.get(k)
        if r and r.ok:
            ex = dict(r.extra)
            ex["ts"] = r.stamp
            extras[k] = ex
    return results, extras


def main():
    rebuild_only = "--rebuild" in sys.argv
    if not PROMPT_FILE.exists():
        print(f"ERROR: missing master prompt at {PROMPT_FILE}", file=sys.stderr)
        return 2
    if not QUICK_PROMPT_FILE.exists():
        print(f"ERROR: missing quick prompt at {QUICK_PROMPT_FILE}", file=sys.stderr)
        return 2
    if not VAULT_PROMPT_FILE.exists():
        print(f"ERROR: missing 2027 vault prompt at {VAULT_PROMPT_FILE}", file=sys.stderr)
        return 2

    prompt_text = PROMPT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
    quick_prompt_text = QUICK_PROMPT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
    vault_prompt_text = VAULT_PROMPT_FILE.read_text(encoding="utf-8").replace("\r\n", "\n").strip()
    con = store.connect(str(DB_PATH))
    con.execute("PRAGMA busy_timeout = 10000")

    extras = {}
    now_ts = int(time.time())
    if not rebuild_only:
        print("Collecting live BTC market feeds...", file=sys.stderr)
        _, extras = collect_all(con)
        now_ts = int(time.time())
        con.execute(
            "INSERT OR REPLACE INTO meta_kv VALUES ('last_extras', ?)",
            (json.dumps({"saved_ts": now_ts, "extras": extras}, ensure_ascii=False),),
        )
        con.commit()
        store.prune_old(con, now_ts)
    else:
        row = con.execute("SELECT value FROM meta_kv WHERE key='last_extras'").fetchone()
        if row and row[0]:
            try:
                cached = json.loads(row[0])
                raw_ex = cached.get("extras") if isinstance(cached, dict) else None
                if isinstance(raw_ex, dict):
                    extras = raw_ex
                    # JSON object keys are strings; restore float keys in order-books bands
                    ob = extras.get("order-books")
                    if isinstance(ob, dict) and isinstance(ob.get("bands"), dict):
                        ob["bands"] = {float(k): v for k, v in ob["bands"].items()}
            except Exception:
                extras = {}
    cur_no = store.get_pack_no(con)
    pack_no = max(1, cur_no) if rebuild_only else (cur_no + 1)

    data_md, meta = pack.build(con, extras=extras, now_ts=now_ts, pack_no=pack_no)
    metrics = meta.pop("metrics", None)
    clean_data_md = data_md.strip() + "\n"
    combined_md = data_md.strip() + "\n\n---\n\n" + prompt_text + "\n"
    quick_combined_md = data_md.strip() + "\n\n---\n\n" + quick_prompt_text + "\n"
    vault_combined_md = data_md.strip() + "\n\n---\n\n" + vault_prompt_text + "\n"

    meta["prompt_version"] = PROMPT_VERSION
    meta["data_chars"] = len(data_md.strip())
    meta["prompt_chars"] = len(prompt_text)
    meta["total_chars"] = len(combined_md)
    meta["quick_prompt_chars"] = len(quick_prompt_text)
    meta["quick_total_chars"] = len(quick_combined_md)
    meta["vault_prompt_chars"] = len(vault_prompt_text)
    meta["vault_total_chars"] = len(vault_combined_md)

    (ROOT / "data.md").write_text(clean_data_md, encoding="utf-8")
    (ROOT / "metrics.json").write_text(json.dumps(metrics, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    (ROOT / "pack.md").write_text(combined_md, encoding="utf-8")
    (ROOT / "pack-quick.md").write_text(quick_combined_md, encoding="utf-8")
    (ROOT / "pack-2027.md").write_text(vault_combined_md, encoding="utf-8")
    (ROOT / "pack.json").write_text(json.dumps(meta, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")

    if not rebuild_only:
        store.set_pack_no(con, pack_no)
        if meta.get("snapshot"):
            store.put_snapshot(con, now_ts, meta["snapshot"])
        store.record_build(con, now_ts, "COMPLETE" if meta["complete"] else "PARTIAL", len(combined_md), f"pack {pack_no}")
    con.close()

    print(
        f"Built PACK {pack_no} ({len(combined_md):,} chars: data {meta['data_chars']:,} + prompt {meta['prompt_chars']:,}) · "
        f"{'COMPLETE' if meta['complete'] else 'PARTIAL'}",
        file=sys.stderr,
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
