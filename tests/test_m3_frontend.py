"""
M3 Frontend static & DOM contract tests for PaddyRicePredictor.
Verifies decluttered 4-tab layout, HTML5 form validity, honest backtest styling,
zero-overflow responsive CSS guards, and mill-owner interactive controls.
"""

from __future__ import annotations

from html.parser import HTMLParser
from pathlib import Path
import re
from typing import Dict, List, Optional, Tuple
import unittest


REPO_ROOT = Path(__file__).resolve().parent.parent
INDEX_HTML = REPO_ROOT / "frontend" / "index.html"
APP_JS = REPO_ROOT / "frontend" / "app.js"
STYLES_CSS = REPO_ROOT / "frontend" / "styles.css"


class _TagCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.by_id: Dict[str, Dict[str, Optional[str]]] = {}
        self.tags: List[Tuple[str, Dict[str, Optional[str]]]] = []

    def handle_starttag(self, tag: str, attrs: List[Tuple[str, Optional[str]]]) -> None:
        attr_map = dict(attrs)
        self.tags.append((tag, attr_map))
        if "id" in attr_map and attr_map["id"]:
            self.by_id[attr_map["id"]] = attr_map


class TestM3FrontendContracts(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.html_text = INDEX_HTML.read_text(encoding="utf-8")
        cls.js_text = APP_JS.read_text(encoding="utf-8")
        cls.css_text = STYLES_CSS.read_text(encoding="utf-8")
        cls.parser = _TagCollector()
        cls.parser.feed(cls.html_text)

    def test_lot_qty_default_satisfies_html5_step_constraint(self) -> None:
        lot_qty = self.parser.by_id.get("lotQty")
        self.assertIsNotNone(lot_qty, "#lotQty input must exist")
        val = int(lot_qty["value"])
        mn = int(lot_qty["min"])
        step = int(lot_qty["step"])
        self.assertGreaterEqual(val, mn)
        self.assertEqual((val - mn) % step, 0, f"#lotQty value={val} min={mn} step={step} fails stepMismatch")

    def test_four_tab_navigation_and_panels_contract(self) -> None:
        tabs = [
            attrs
            for tag, attrs in self.parser.tags
            if tag == "button" and attrs.get("role") == "tab" and "data-view" in attrs
        ]
        self.assertEqual([t["data-view"] for t in tabs], ["procurement", "crush", "godown", "audit"])
        self.assertEqual(tabs[0].get("aria-selected"), "true")
        for tab in tabs[1:]:
            self.assertEqual(tab.get("aria-selected"), "false")

        panels = [
            attrs
            for _, attrs in self.parser.tags
            if "data-view-panel" in attrs
        ]
        self.assertEqual([p["data-view-panel"] for p in panels], ["procurement", "crush", "godown", "audit"])
        self.assertNotIn("hidden", panels[0])
        for panel in panels[1:]:
            self.assertIn("hidden", panel)

    def test_required_m3_elements_and_mill_owner_controls_present(self) -> None:
        required_ids = [
            "freshnessBar",
            "freshnessBadges",
            "freshnessTimestamp",
            "morningBrief",
            "morningBriefList",
            "maxSafePaddyBid",
            "forecastConfidenceBadge",
            "chkDryBasis",
            "inpArbMoisture",
            "inpArbBardana",
            "inpSellaPrice",
            "inpGoldenPrice",
            "crushAdvancedDetails",
            "inpBranRate",
            "inpHuskRate",
            "inpBrokenRate",
            "inpRejectionPct",
            "inpTargetFob",
            "inpPortFreight",
            "mundraNetbackBadge",
        ]
        for elem_id in required_ids:
            self.assertIn(elem_id, self.parser.by_id, f"Missing required element #{elem_id}")

        self.assertIn("data-reverse-fob", self.parser.by_id["maxSafePaddyBid"])
        self.assertIn("data-morning-brief", self.parser.by_id["morningBrief"])
        self.assertIn("data-freshness-bar", self.parser.by_id["freshnessBar"])
        self.assertIn("data-arb-moisture", self.parser.by_id["inpArbMoisture"])
        self.assertIn("data-arb-bardana", self.parser.by_id["inpArbBardana"])
        self.assertIn("data-moisture-toggle", self.parser.by_id["chkDryBasis"])

        # Range buttons preserve 90/365/1420 and add 120
        ranges = [
            attrs["data-range"]
            for _, attrs in self.parser.tags
            if "data-range" in attrs
        ]
        self.assertEqual(ranges, ["90", "120", "365", "1420"])

    def test_app_js_honest_backtest_and_clean_landed_cell(self) -> None:
        # Must never hardcode .delta-up unconditionally on backtest rows
        self.assertNotRegex(
            self.js_text,
            r'<span class="delta-up">\(vs ₹\$\{b14\.naive_rmse_inr\}\)</span>',
        )
        self.assertIn('skill > 0 ? "delta-up" : (skill < 0 ? "delta-down" : "delta-neutral")', self.js_text)

        # data-landed-inr cell must only contain the formatted INR value
        m = re.search(
            r'<td[^>]*data-landed-inr="\$\{esc\(m\.landed_mill_gate_qtl\)\}"[^>]*>(.*?)</td>',
            self.js_text,
            re.DOTALL,
        )
        self.assertIsNotNone(m, "Missing data-landed-inr table cell in renderMandiArbitrage")
        self.assertEqual(m.group(1).strip(), "<strong>${fmtInr(m.landed_mill_gate_qtl)}</strong>")

        # Exact endpoint check for WhatsApp ingestion
        self.assertIn('fetch("/api/ingest-whatsapp"', self.js_text)
        self.assertNotIn("/api/whatsapp-ingest", self.js_text)

    def test_styles_css_zero_overflow_guards_present(self) -> None:
        self.assertIn("overflow-x: clip;", self.css_text)
        self.assertIn("[hidden] {\n  display: none !important;\n}", self.css_text)
        self.assertIn("min-width: 0;", self.css_text)
        self.assertIn("minmax(min(", self.css_text)
        self.assertIn("@media (max-width: 640px)", self.css_text)

    def test_asset_toggles_have_tab_aria_distinct_from_primary_nav(self) -> None:
        asset_tabs = [
            attrs
            for tag, attrs in self.parser.tags
            if tag == "button" and "data-asset" in attrs
        ]
        self.assertEqual(
            [t["data-asset"] for t in asset_tabs],
            ["paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"],
        )
        for idx, tab in enumerate(asset_tabs):
            self.assertEqual(tab.get("role"), "tab")
            self.assertEqual(tab.get("aria-selected"), "true" if idx == 0 else "false")
            self.assertNotIn("data-view", tab)
            self.assertNotIn("primary-tab", tab.get("class", ""))

    def test_chart_tick_collision_guard_and_split_hint_bounds(self) -> None:
        self.assertIn("const foreW = pad.left + plotW - todayX;", self.js_text)
        self.assertIn('ctx.measureText(cand).width <= foreW - 8', self.js_text)
        self.assertIn('"90D (28%)"', self.js_text)
        self.assertIn("p.right + 10 <= left || right + 10 <= p.left", self.js_text)
        self.assertIn("if (left < plotLeft || right > plotRight) continue;", self.js_text)

    def test_snapshot_helper_and_error_toast_handling(self) -> None:
        self.assertIn("async function applyUpdatedSnapshot(snap)", self.js_text)
        self.assertEqual(self.js_text.count("await applyUpdatedSnapshot(data.snapshot);"), 2)
        self.assertIn("renderAll({ preserveCrushInputs: true });", self.js_text)
        self.assertIn("async function readErrorMessage(res)", self.js_text)
        for err_prefix in (
            "Crush simulation failed:",
            "Failed to remove godown stack:",
            "Live sync failed:",
            "WhatsApp ingest failed:",
            "Failed to save godown stack:",
        ):
            self.assertIn(err_prefix, self.js_text)


if __name__ == "__main__":
    unittest.main()
