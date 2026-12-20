import copy
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import pack
import run
from sources import DAY, FOUR
from vwap_shield import RULES_STATUS, chart_points, evaluate

DATA = Path(__file__).resolve().parents[1] / "examples" / "candles.json"


class ShieldTests(unittest.TestCase):
    def setUp(self):
        self.p = json.loads(DATA.read_text(encoding="utf-8"))
        self.end = self.p["observed_unix_s"] // FOUR * FOUR

    def test_real_snapshot_independent_check(self):
        a = evaluate(self.p)
        d = a["diagnostics"]
        sec = d["secondary_diagnostics"]
        # Secondary SMA-seeded / alternative VWAPs still match prototype regression values
        for val, expected in [
            (sec["vwap90_quote_base"], 47129.67),
            (d["vwap90_hlc3"], 47082.02),
            (sec["vwap90_close"], 47064.32),
            (sec["atr14_sma_seeded"], 1072.47),
        ]:
            self.assertAlmostEqual(val, expected, places=2)
        self.assertAlmostEqual(d["upper"], d["vwap90_hlc3"] + d["atr14"] / 2.0)
        self.assertAlmostEqual(d["lower"], d["vwap90_hlc3"] - d["atr14"] / 2.0)
        self.assertFalse(d["entry_conditions_met"])
        self.assertTrue(d["exit_conditions_met"])
        self.assertEqual(d["market_signal"], -1)
        self.assertEqual(a["rules_status"], RULES_STATUS)
        self.assertEqual(a["position"], "UNKNOWN")
        self.assertIsNone(a["active_stop_loss"])
        self.assertIsNone(a["hypothetical_entry_stop_loss"])

    def test_fail_closed(self):
        for bars in (396, 749):
            c = copy.deepcopy(self.p["candles"])
            c["4h"] = c["4h"][-bars:]
            r = evaluate(pack.build(self.end, c))
            self.assertEqual(r["data_status"], "WARMING_UP")
            self.assertIsNone(r["diagnostics"])
            self.assertIsNone(r["verified_signal"])

    def test_no_future_bars(self):
        for offset in [1, 3, 20, 50]:
            end = self.end - FOUR * offset
            sliced = {
                k: [r for r in v if r[0] + (DAY if k == "1d" else FOUR) <= end]
                for k, v in self.p["candles"].items()
            }
            self.assertEqual(evaluate(self.p, end), evaluate(pack.build(end, sliced)))
        self.assertEqual(evaluate(self.p, self.end - 51 * FOUR)["data_status"], "WARMING_UP")
        with self.assertRaises(ValueError):
            evaluate(self.p, self.end + FOUR)

    def test_midnight_bar_open_shift_alignment(self):
        midnight = self.end // DAY * DAY
        # Bar closing at 00:00 UTC has open 20:00 UTC previous day -> uses D-1 daily close
        at_midnight = evaluate(self.p, midnight)
        # Bar closing at 04:00 UTC has open 00:00 UTC today -> uses D daily close (midnight)
        after_midnight = evaluate(self.p, midnight + FOUR)
        self.assertNotEqual(at_midnight["daily_ref_close_utc"], after_midnight["daily_ref_close_utc"])
        # Bar closing at 08:00 UTC shares the same daily ref as 04:00 UTC
        at_08 = evaluate(self.p, midnight + 2 * FOUR)
        self.assertEqual(after_midnight["daily_ref_close_utc"], at_08["daily_ref_close_utc"])
        # Verify exact 24h lag at midnight close
        before_midnight = evaluate(self.p, midnight - FOUR)
        self.assertEqual(before_midnight["daily_ref_close_utc"], at_midnight["daily_ref_close_utc"])

    def test_plotted_history(self):
        points = chart_points(self.p)
        self.assertEqual(len(points), 48)
        for pt in points[::9] + [points[-1]]:
            r = evaluate(self.p, pt["end"])
            for k in ("close", "upper", "lower", "vwap90_hlc3", "ema120"):
                self.assertEqual(pt[k], r["diagnostics"][k])

    def test_replay_is_isolated_and_deterministic(self):
        with tempfile.TemporaryDirectory() as d:
            root = Path(d)
            _, out = run.execute(DATA, root)
            saved = {p.name: p.read_bytes() for p in out.iterdir()}
            run.execute(DATA, root)
            self.assertEqual(saved, {p.name: p.read_bytes() for p in out.iterdir()})
            self.assertFalse((root / "state").exists())
            self.assertIn(b"Historical replay", saved["index.html"])
            self.assertIn(b"SGT (UTC+8)", saved["index.html"])
            self.assertIn(b"REPLAY", saved["report.md"])
            self.assertIn(b"Recent 12 Closed 4H Bars", saved["report.md"])
            self.assertIn(b"Operational Guardrails for AI Review", saved["report.md"])

    def test_repeat_close_idempotent(self):
        with tempfile.TemporaryDirectory() as d:
            with patch("sources.collect", return_value=(self.p["observed_unix_s"], self.p["candles"])):
                with patch.dict("os.environ", {"GITHUB_RUN_NUMBER": "42"}):
                    _, out = run.execute(None, Path(d))
                    self.assertIn("PACK #42", (out / "report.md").read_text(encoding="utf-8"))
                with patch.dict("os.environ", {}, clear=False):
                    run.execute(None, Path(d))
            db = sqlite3.connect(str(Path(d) / "state/vwap_shield.db"))
            try:
                self.assertEqual(db.execute("SELECT COUNT(*) FROM klines").fetchone()[0], 1300)
                self.assertEqual(db.execute("SELECT COUNT(*) FROM evaluations").fetchone()[0], 1)
            finally:
                db.close()
