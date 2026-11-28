"""
End-to-end tests for WhatsApp NLP Parsing, Western UP Master Series,
Multi-Horizon Conformal Forecasting, Crush Margin Economics, and Mandi Arbitrage.
"""

import os
import tempfile
import time
import unittest

from backend.database import ingest_live_whatsapp_text, rebuild_database
from backend.forecaster import build_full_intelligence_snapshot, compute_crush_margin
from backend.parser import parse_whatsapp_corpus


class BasmatiIntelligenceTests(unittest.TestCase):
    def test_whatsapp_parser_extracts_up_combine_and_golden_sella(self):
        sample = """27/11/26, 11:15 am - +91 95205 30678: *INTERNATIONAL SMS SERVICE*
DATED-27-11-2026
*KHAIR MANDI-UP {खैर मंडी उत्तरप्रदेश}*
1718 PADDY COMBINED 4520-4700+(40)
1509 PADDY COMBINED 4320-4480+(20)
FRESH ARRIVAL 22000 BAGS AROUND

27/11/26, 4:30 pm - +91 95205 30678: *INTERNATIONAL SMS SERVICE*
DATED-27-11-2026
TODAY
UP LINE SE
NEW 1718 GOLDEN SELA 9580 LOAD
SUPPLE TEK (KS)
KETT 33 PLUS
QUANTITY 120 TON
KE VYAPAR HUYE
"""
        parsed = parse_whatsapp_corpus(sample)
        self.assertEqual(len(parsed["paddy_quotes"]), 2)
        q1718 = next(q for q in parsed["paddy_quotes"] if q["variety"] == "1718")
        self.assertEqual(q1718["mandi_code"], "KHAIR")
        self.assertEqual(q1718["is_western_up"], 1)
        self.assertEqual(q1718["harvest_type"], "COMBINED")
        self.assertEqual(q1718["arrival_bags"], 22000)
        self.assertGreater(q1718["modal_price"], 4550)

        self.assertEqual(len(parsed["rice_quotes"]), 1)
        rq = parsed["rice_quotes"][0]
        self.assertEqual(rq["variety"], "1718")
        self.assertEqual(rq["grade"], "GOLDEN_SELLA")
        self.assertEqual(rq["kett_whiteness"], 33)
        self.assertEqual(rq["tonnage_mt"], 120)
        self.assertIn("Supple Tek", rq["buyer_names"])

    def test_crush_calculator_mass_balance_and_golden_sella_comparison(self):
        res = compute_crush_margin("1718", paddy_price=4600.0, sella_price=8850.0, golden_price=9600.0)
        self.assertIn("sella", res)
        self.assertIn("golden_sella", res)
        self.assertGreater(res["golden_sella"]["net_margin_per_qtl_paddy"], res["sella"]["net_margin_per_qtl_paddy"])
        self.assertEqual(res["optimal_boiler_line"], "Golden Sella")

    def test_full_snapshot_speed_calibration_and_live_ingest(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_db = os.path.join(tmpdir, "test_basmati.db")
            stats = rebuild_database(force=True, db_path=test_db)
            self.assertGreater(stats["paddy_quotes"], 2500)
            self.assertGreater(stats["rice_quotes"], 1200)

            t0 = time.time()
            snap = build_full_intelligence_snapshot("aligarh", db_path=test_db)
            elapsed = time.time() - t0
            self.assertLess(elapsed, 12.0, f"Snapshot took {elapsed:.2f}s — expected <12s")

            for v in ("1718", "1121", "1509"):
                vd = snap["varieties"][v]
                for ak in ("paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"):
                    f = vd["forecasts"][ak]
                    h30 = f["horizons"]["30d"]
                    self.assertLess(h30["p10_bear"], h30["p50_base"])
                    self.assertLess(h30["p50_base"], h30["p90_bull"])
                    self.assertLess(f["backtest"]["14d"]["mape_pct"], 5.0)
                    self.assertGreaterEqual(f["backtest"]["14d"]["conformal_coverage_pct"], 70.0)

            # Live WhatsApp message ingestion updates DB cleanly
            ing = ingest_live_whatsapp_text(
                "28/11/26, 1:10 pm - Broker: *ALIGARH MANDI-UP*\n1718 PADDY COMBINED 4620-4780+(50)\nFRESH ARRIVAL 12000 BAGS",
                db_path=test_db,
            )
            self.assertEqual(ing["paddy_extracted"], 1)


if __name__ == "__main__":
    unittest.main()
