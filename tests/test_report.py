import json
import tempfile
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

import pack
import sources
from run import execute, main
from vwap_shield import evaluate


class OutputTests(unittest.TestCase):
    def setUp(self):
        self.src = Path(__file__).resolve().parents[1] / "examples" / "candles.json"
        self.p = json.loads(self.src.read_text("utf-8"))

    def test_reverse_sources_not_permitted(self):
        bad = self.p.copy()
        bad["venue"] = "okx"
        bad.pop("sha256")
        bad["sha256"] = pack.digest(bad)
        with self.assertRaises(ValueError):
            evaluate(bad)

    def test_no_trading_levels_for_stale_data(self):
        c = self.p["candles"]
        c["4h"].pop()
        r = evaluate(pack.build(self.p["observed_unix_s"], c))
        self.assertEqual(r["data_status"], "STALE")
        self.assertIsNone(r["diagnostics"])
        self.assertIsNone(r["verified_signal"])

    def test_closed_day_and_bar_cutoff(self):
        now = self.p["observed_unix_s"]
        calls = []

        def get(resource, **query):
            calls.append(resource)
            if resource == "time":
                return {"serverTime": now * 1000}
            self.assertEqual(query["symbol"], "BTCUSDT")
            key = query["interval"]
            width, target, _ = sources.WINDOWS[key]
            self.assertEqual(query["limit"], target + 1)
            return [[t * 1000, o, h, l, c, v, (t + width) * 1000 - 1, q] for t, o, h, l, c, v, q in self.p["candles"][key]]

        self.assertEqual(pack.build(*sources.collect(get, lambda: now)), self.p)
        self.assertEqual(calls, ["time", "klines", "klines"])

    def test_error_replaces_previous_snapshot(self):
        with tempfile.TemporaryDirectory() as name:
            with patch("run.ROOT", Path(name)), patch("sys.argv", ["run.py"]), patch("sys.stderr"):
                with patch("sources.collect", return_value=(self.p["observed_unix_s"], self.p["candles"])):
                    _, out = execute(None, Path(name))
                with patch("sources.collect", side_effect=OSError("Test feed unavailable")):
                    self.assertEqual(main(), 1)
                self.assertFalse((out / "packet.json").exists())
                self.assertIn("unavailable", (out / "index.html").read_text(encoding="utf-8"))
                self.assertEqual(json.loads((out / "report.json").read_text())["data_status"], "ERROR")

    def test_three_formula_difference(self):
        a = evaluate(self.p)["diagnostics"]
        sec = a["secondary_diagnostics"]
        rows = self.p["candles"]["4h"][-90:]
        vol = sum(D(str(r[5])) for r in rows)
        cash = sum(D(str(r[6])) for r in rows)
        self.assertAlmostEqual(sec["vwap90_quote_base"], float(cash / vol), places=8)
        self.assertNotEqual(sec["vwap90_quote_base"], a["vwap90_hlc3"])
        self.assertNotEqual(sec["vwap90_close"], a["vwap90_hlc3"])
