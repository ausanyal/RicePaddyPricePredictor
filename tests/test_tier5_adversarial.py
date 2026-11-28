"""
Tier-5 Adversarial Security, Concurrency, Numerical Boundary & Sync Verification Suite.

Uses 100% Python 3.9+ / 3.12 standard library (zero Chrome / external dependencies)
so it runs cleanly in both local and `Dockerfile` (`python:3.12-slim`) environments.
Covers T5-01 through T5-10 plus backend/JS contracts for T5-11.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import os
import tempfile
import threading
import unittest
import urllib.error
from pathlib import Path
from typing import Any, Dict, List
from unittest import mock

import backend.server as srv_mod
from backend import live_sources
from backend.database import get_connection, rebuild_database
from backend.forecaster import train_and_forecast_variety
from backend.parser import parse_whatsapp_corpus
from tests.e2e.test_e2e_api import (
    EphemeralServerHarness,
    _FakeHTTPResponse,
    _failing_urlopen,
    _healthy_urlopen_router,
)

REPO_ROOT = Path(__file__).resolve().parent.parent


def _strict_json_loads(raw_bytes: bytes) -> Any:
    def _reject_constant(token: str) -> Any:
        raise ValueError(f"Non-RFC8259 JSON token: {token}")

    return json.loads(raw_bytes.decode("utf-8"), parse_constant=_reject_constant)


class Tier5AdversarialTests(unittest.TestCase):
    def test_t5_01_extreme_float_1e308_rejected_and_strict_rfc8259_json(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                for payload in (
                    {"variety": "1718", "paddy_price": 1e308},
                    {"variety": "1718", "sella_price": 1e308},
                    {"variety": "1718", "golden_price": 1e308},
                    {"variety": "1718", "paddy_price": 4500, "target_fob_usd_mt": 1e308},
                    {"variety": "1718", "paddy_price": 4500, "usd_inr": 1e308},
                    {"variety": "1718", "paddy_price": 4500, "overrides": {"bran_rate_kg": 1e308}},
                ):
                    st, _, raw = h.request(
                        "POST",
                        "/api/crush-simulate",
                        body=json.dumps(payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(st, 400, f"Expected 400 for {payload}, got {st}")
                    data = _strict_json_loads(raw)
                    self.assertIn("error", data)

                for lot_payload in (
                    {"lot_code": "X-1", "quantity_qtl": 1e308, "buy_price_qtl": 4500},
                    {"lot_code": "X-2", "quantity_qtl": 100, "buy_price_qtl": 1e308},
                ):
                    st_l, _, raw_l = h.request(
                        "POST",
                        "/api/lots",
                        body=json.dumps(lot_payload).encode("utf-8"),
                        headers={"Content-Type": "application/json"},
                    )
                    self.assertEqual(st_l, 400, f"Expected 400 for lot {lot_payload}, got {st_l}")
                    data_l = _strict_json_loads(raw_l)
                    self.assertIn("error", data_l)

                # Subsequent GET /api/intelligence must remain unpoisoned strict RFC 8259 JSON
                st_i, _, raw_i = h.request("GET", "/api/intelligence?cluster=aligarh")
                self.assertEqual(st_i, 200)
                snap = _strict_json_loads(raw_i)
                self.assertIn("varieties", snap)

    def test_t5_02_commodityonline_html_ignores_year_tokens_in_date_cells(self) -> None:
        html_before = (
            "<table><tr><th>Market</th><th>Commodity</th><th>Variety</th><th>Date</th><th>Min</th><th>Max</th><th>Modal</th></tr>"
            "<tr><td>Khair</td><td>Paddy(Dhan)(Basmati)</td><td>1718</td><td>28/11/2026</td><td>4600</td><td>4780</td><td>4710</td></tr>"
            "</table>"
        )
        html_after = (
            "<table><tr><th>Market</th><th>Commodity</th><th>Variety</th><th>Min</th><th>Max</th><th>Modal</th><th>Date</th></tr>"
            "<tr><td>Khair</td><td>Paddy(Dhan)(Basmati)</td><td>1718</td><td>4600</td><td>4780</td><td>4710</td><td>28/11/2026</td></tr>"
            "</table>"
        )
        for idx, html_doc in enumerate((html_before, html_after)):
            quotes = live_sources._parse_commodityonline_html(html_doc)
            self.assertEqual(len(quotes), 1, f"Case {idx}: expected 1 quote, got {quotes}")
            q = quotes[0]
            self.assertEqual(q["quote_date"], "2026-11-28")
            self.assertEqual(q["min_price"], 4600.0)
            self.assertEqual(q["max_price"], 4780.0)
            self.assertEqual(q["modal_price"], 4710.0)

    def test_t5_03_future_date_whatsapp_bounded_and_arbitrage_preserved(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                st0, _, before = h.get_json("/api/intelligence?cluster=aligarh")
                self.assertEqual(st0, 200)
                before_days = int(before["dataset_summary"]["master_days"])
                before_mandis = len(before["varieties"]["1718"]["mandi_arbitrage"])
                self.assertGreaterEqual(before_mandis, 15)

                for future_d in ("01/01/2035", "01/01/2099"):
                    sms = (
                        f"{future_d}, 10:00 am - Broker: *KHAIR MANDI-UP*\n"
                        "1718 PADDY COMBINED 4650-4780\n"
                    )
                    st, _, res = h.post_json("/api/ingest-whatsapp", {"text": sms, "cluster": "aligarh"})
                    self.assertEqual(st, 400, f"Expected 400 for far-future date {future_d}, got {st}: {res}")
                    self.assertIn("error", res)

                st_after, _, after = h.get_json("/api/intelligence?cluster=aligarh")
                self.assertEqual(st_after, 200)
                self.assertEqual(int(after["dataset_summary"]["master_days"]), before_days)
                self.assertGreaterEqual(len(after["varieties"]["1718"]["mandi_arbitrage"]), 15)

    def test_t5_04_fetch_live_fx_rejects_nan_inf_negative_and_out_of_range(self) -> None:
        bad_values = ['"NaN"', '"Infinity"', "-50", "0", "true", "9999"]
        for raw_inr in bad_values:
            body_bytes = f'{{"result":"success","rates":{{"INR":{raw_inr}}}}}'.encode("utf-8")

            def _fake_bad_fx(url_or_req: Any, *args: Any, **kwargs: Any) -> _FakeHTTPResponse:
                return _FakeHTTPResponse(body_bytes)

            with mock.patch("urllib.request.urlopen", side_effect=_fake_bad_fx):
                fx_res = live_sources.fetch_live_fx(timeout_sec=1.0, fallback_fx=92.99, fallback_date="2026-11-27")
                self.assertFalse(fx_res["is_live"], f"Accepted invalid INR={raw_inr} as live!")
                self.assertEqual(fx_res["usd_inr"], 92.99)
                self.assertEqual(fx_res["meta"]["status"], "cached_fallback")

    def test_t5_05_constant_price_series_skill_not_inflated_and_empty_rows_safe(self) -> None:
        start_d = dt.date(2026, 5, 1)
        const_rows: List[Dict[str, Any]] = [
            {
                "series_date": (start_d + dt.timedelta(days=i)).isoformat(),
                "variety": "1718",
                "paddy_combine_up": 4500.0,
                "paddy_combine_bellwether": 4655.0,
                "rice_sella_up": 8850.0,
                "rice_golden_sella_up": 9550.0,
                "up_arrival_bags": 50000,
                "exporter_deals": 2,
                "sentiment_index": 0.0,
                "usd_inr": 92.5,
                "ramadan_impulse": 0.0,
                "data_source": "whatsapp_direct",
            }
            for i in range(180)
        ]
        res_const = train_and_forecast_variety(const_rows, "1718")
        bt14 = res_const["paddy_combine_up"]["backtest"]["14d"]
        self.assertEqual(bt14["skill_vs_naive_pct"], 0.0)
        self.assertEqual(bt14["confidence_tier"], "Low")

        # Empty rows must not raise IndexError and must preserve schema
        res_empty = train_and_forecast_variety([], "1718")
        self.assertEqual(
            set(res_empty.keys()),
            {"paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"},
        )
        for ak in ("paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"):
            self.assertEqual(len(res_empty[ak]["daily_forecast_curve"]), 90)
            self.assertEqual(res_empty[ak]["backtest"]["confidence_tier"], "Low")
            self.assertEqual(res_empty[ak]["backtest"]["n_eval_real"], 0)

    def test_t5_06_server_rejects_oversized_body_nonstring_text_blank_lot_and_bad_enums(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                # 1. Oversized body (Content-Length > MAX_BODY_BYTES) -> 413
                st_big, _, raw_big = h.request(
                    "POST",
                    "/api/crush-simulate",
                    body=None,
                    headers={
                        "Content-Type": "application/json",
                        "Content-Length": str(srv_mod.MAX_BODY_BYTES + 64),
                    },
                )
                self.assertIn(st_big, (400, 413))
                self.assertIn("error", _strict_json_loads(raw_big))

                # 2. Non-string text on /api/ingest-whatsapp -> 400
                for bad_text in (None, 123, ["a"], {"a": 1}, "   "):
                    st_t, _, res_t = h.post_json("/api/ingest-whatsapp", {"text": bad_text})
                    self.assertEqual(st_t, 400, f"Expected 400 for text={bad_text!r}, got {st_t}")
                    self.assertIn("error", res_t)

                # 3. Blank lot_code & invalid variety / asset_type on /api/lots -> 400
                for bad_lot in (
                    {"lot_code": "   ", "variety": "1718", "asset_type": "paddy_combine"},
                    {"lot_code": "L-1", "variety": "9999", "asset_type": "paddy_combine"},
                    {"lot_code": "L-2", "variety": "1718", "asset_type": "bogus"},
                ):
                    st_l, _, res_l = h.post_json("/api/lots", bad_lot)
                    self.assertEqual(st_l, 400, f"Expected 400 for lot={bad_lot}, got {st_l}")
                    self.assertIn("error", res_l)

                # 4. Minimal _CACHED_LIVE_FEEDS={"sources":{}} on /api/ingest-whatsapp must not KeyError
                with srv_mod._CACHE_LOCK:
                    srv_mod._CACHED_LIVE_FEEDS = {"sources": {}, "usd_inr": 92.5}
                sms = "27/11/26, 11:00 am - Broker: *KHAIR MANDI-UP*\n1718 PADDY COMBINED 4610-4760+(25)\n"
                st_ok, _, res_ok = h.post_json("/api/ingest-whatsapp", {"text": sms})
                self.assertEqual(st_ok, 200)
                self.assertEqual(res_ok["ingestion"]["paddy_extracted"], 1)

    def test_t5_07_whatsapp_utf8_bom_and_crlf_unicode_hindi_emoji_preservation(self) -> None:
        raw = "\ufeff[25/11/2026, 10:15:00 am] Broker 🌾: *KHAIR MANDI-UP*\r\n1718 PADDY COMBINED 4600-4750+(25)\r\n"
        parsed = parse_whatsapp_corpus(raw)
        self.assertEqual(len(parsed["paddy_quotes"]), 1)
        q = parsed["paddy_quotes"][0]
        self.assertEqual(q["quote_date"], "2026-11-25")
        self.assertEqual(q["price_change"], 25.0)
        self.assertEqual(q["mandi_code"], "KHAIR")

    def test_t5_08_http_get_text_unknown_charset_and_binary_bytes_fallback(self) -> None:
        fake_resp = _FakeHTTPResponse(
            b"\xff\xfehello",
            status=200,
            headers={"Content-Type": "text/html; charset=bogus-xyz"},
        )
        with mock.patch("urllib.request.urlopen", return_value=fake_resp):
            txt = live_sources.http_get_text("https://example.com/test", timeout_sec=1.0)
        self.assertIn("hello", txt)

    def test_t5_09_static_path_traversal_sibling_prefix_and_url_encoded_probes(self) -> None:
        # Sibling prefix directory attack must return None
        self.assertIsNone(srv_mod.resolve_frontend_path("/../frontend_secret/key.txt"))
        self.assertIsNone(srv_mod.resolve_frontend_path("/index.html\x00.js"))
        self.assertIsNotNone(srv_mod.resolve_frontend_path("/app.js"))

        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                for probe in (
                    "/%2e%2e/backend/server.py",
                    "//etc/passwd",
                    "/.env",
                    "/index.html%00.js",
                    "/../frontend_secret/key.txt",
                ):
                    st, _, raw = h.request("GET", probe)
                    body = raw.decode("utf-8", errors="replace")
                    self.assertIn(st, (200, 400, 403, 404))
                    self.assertNotIn("ThreadingHTTPServer", body)
                    self.assertNotIn("DATA_GOV_API_KEY", body)
                    self.assertNotIn("root:x:0:0", body)

    def test_t5_10_concurrent_mixed_api_stress_no_sqlite_lock_or_cache_race(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_healthy_urlopen_router):
            with EphemeralServerHarness(copy_seed=True) as h:
                # Warm snapshot once
                st_init, _, _ = h.get_json("/api/intelligence?cluster=aligarh")
                self.assertEqual(st_init, 200)

                errors: List[str] = []
                lock = threading.Lock()
                clusters = ("aligarh", "bulandshahr", "mathura", "bareilly")
                varieties = ("1718", "1121", "1509")

                def _worker(idx: int) -> None:
                    try:
                        kind = idx % 5
                        cl = clusters[idx % len(clusters)]
                        var = varieties[idx % len(varieties)]
                        if kind == 0:
                            st, _, raw = h.request(
                                "GET",
                                f"/api/intelligence?cluster={cl}&variety={var}&moisture=16.0&bardana=40",
                            )
                            if st != 200:
                                raise AssertionError(f"GET intelligence status={st}")
                            snap = _strict_json_loads(raw)
                            if snap["cluster"]["id"] != cl:
                                raise AssertionError(f"Cluster mismatch: expected {cl}, got {snap['cluster']['id']}")
                            if snap["morning_brief"]["best_buy_variety"] != var:
                                raise AssertionError(f"Morning brief variety mismatch: {var}")
                        elif kind == 1:
                            st, _, raw = h.request(
                                "POST",
                                "/api/crush-simulate",
                                body=json.dumps({"variety": var, "paddy_price": 4500 + idx}).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                            )
                            if st != 200:
                                raise AssertionError(f"POST crush status={st}")
                            _strict_json_loads(raw)
                        elif kind == 2:
                            st, _, raw = h.request(
                                "POST",
                                "/api/sync-live",
                                body=json.dumps({"cluster": cl, "variety": var}).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                            )
                            if st != 200:
                                raise AssertionError(f"POST sync-live status={st}")
                            _strict_json_loads(raw)
                        elif kind == 3:
                            sms = (
                                f"28/11/26, 11:{idx % 60:02d} am - B{idx}: *KHAIR MANDI-UP*\n"
                                f"1718 PADDY COMBINED {4550 + idx}-{4700 + idx}\n"
                            )
                            st, _, raw = h.request(
                                "POST",
                                "/api/ingest-whatsapp",
                                body=json.dumps({"text": sms, "cluster": cl, "variety": var}).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                            )
                            if st != 200:
                                raise AssertionError(f"POST ingest status={st}")
                            _strict_json_loads(raw)
                        else:
                            st, _, raw = h.request(
                                "POST",
                                "/api/lots",
                                body=json.dumps({
                                    "lot_code": f"STRESS-{idx}",
                                    "variety": var,
                                    "asset_type": "paddy_combine",
                                    "quantity_qtl": 500 + idx,
                                    "buy_price_qtl": 4500,
                                    "cluster": cl,
                                }).encode("utf-8"),
                                headers={"Content-Type": "application/json"},
                            )
                            if st != 200:
                                raise AssertionError(f"POST lots status={st}")
                            _strict_json_loads(raw)
                    except Exception as exc:
                        with lock:
                            errors.append(f"worker {idx}: {type(exc).__name__}: {exc}")

                threads = [threading.Thread(target=_worker, args=(i,)) for i in range(28)]
                for t in threads:
                    t.start()
                for t in threads:
                    t.join(timeout=45.0)

                self.assertEqual(errors, [], f"Concurrent stress failures: {errors}")

    def test_t5_11_morning_brief_variety_sync_and_frontend_abort_guard_contract(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                # 1. Default GET /api/intelligence (no moisture) must match explicit moisture=14.0&bardana=0.0
                st_def, _, snap_def = h.get_json("/api/intelligence?cluster=aligarh&variety=1718")
                st_14, _, snap_14 = h.get_json("/api/intelligence?cluster=aligarh&variety=1718&moisture=14.0&bardana=0.0")
                self.assertEqual((st_def, st_14), (200, 200))
                bid_1718_def = round(float(snap_def["varieties"]["1718"]["export_netback"]["max_safe_paddy_bid_inr"]))
                bid_1718_14 = round(float(snap_14["varieties"]["1718"]["export_netback"]["max_safe_paddy_bid_inr"]))
                self.assertEqual(bid_1718_def, bid_1718_14)
                self.assertEqual(
                    snap_def["morning_brief"]["summary_lines"][0],
                    snap_14["morning_brief"]["summary_lines"][0],
                )
                self.assertIn(f"₹{bid_1718_14:,}", snap_def["morning_brief"]["summary_lines"][0])

                # 2. Custom moisture=22.0 on variety=1121
                st, _, snap = h.get_json("/api/intelligence?cluster=aligarh&variety=1121&moisture=22.0")
                self.assertEqual(st, 200)
                self.assertEqual(snap["morning_brief"]["best_buy_variety"], "1121")
                self.assertIn("morning_brief_by_variety", snap)
                self.assertEqual(set(snap["morning_brief_by_variety"].keys()), {"1718", "1121", "1509"})
                bid_1121_22 = round(float(snap["varieties"]["1121"]["export_netback"]["max_safe_paddy_bid_inr"]))
                self.assertIn(f"₹{bid_1121_22:,}", snap["morning_brief"]["summary_lines"][0])

                _, _, snap_1121_14 = h.get_json("/api/intelligence?cluster=aligarh&variety=1121&moisture=14.0")
                bid_1121_14 = round(float(snap_1121_14["varieties"]["1121"]["export_netback"]["max_safe_paddy_bid_inr"]))
                self.assertLess(bid_1121_22, bid_1121_14)

                # 3. POST /api/sync-live preserves default 14.0% when omitted AND honors explicit moisture=22.0
                st_s0, _, sync_res0 = h.post_json("/api/sync-live", {"cluster": "aligarh", "variety": "1121"})
                self.assertEqual(st_s0, 200)
                self.assertEqual(
                    round(float(sync_res0["snapshot"]["varieties"]["1121"]["export_netback"]["max_safe_paddy_bid_inr"])),
                    bid_1121_14,
                )
                self.assertIn(f"₹{bid_1121_14:,}", sync_res0["snapshot"]["morning_brief"]["summary_lines"][0])

                st_s, _, sync_res = h.post_json(
                    "/api/sync-live",
                    {"cluster": "aligarh", "variety": "1121", "moisture": 22.0, "bardana": 0.0},
                )
                self.assertEqual(st_s, 200)
                self.assertEqual(sync_res["snapshot"]["morning_brief"]["best_buy_variety"], "1121")
                self.assertEqual(
                    round(float(sync_res["snapshot"]["varieties"]["1121"]["export_netback"]["max_safe_paddy_bid_inr"])),
                    bid_1121_22,
                )
                self.assertIn(f"₹{bid_1121_22:,}", sync_res["snapshot"]["morning_brief"]["summary_lines"][0])

                # 4. POST /api/ingest-whatsapp honors moisture=22.0 and default 14.0%
                sms = (
                    "28/11/26, 11:00 am - Broker: *KHAIR MANDI-UP*\n"
                    "1121 PADDY COMBINED 4950-5120+(20)\n"
                )
                st_w, _, wa_res = h.post_json(
                    "/api/ingest-whatsapp",
                    {"text": sms, "cluster": "aligarh", "active_variety": "1121", "moisture": 22.0, "bardana": 0.0},
                )
                self.assertEqual(st_w, 200)
                wa_bid = round(float(wa_res["snapshot"]["varieties"]["1121"]["export_netback"]["max_safe_paddy_bid_inr"]))
                self.assertEqual(wa_bid, bid_1121_22)
                self.assertIn(f"₹{wa_bid:,}", wa_res["snapshot"]["morning_brief"]["summary_lines"][0])

                # 5. POST /api/lots & DELETE /api/lots/<id> preserve 14.0% default AND 22.0% moisture parity
                st_l0, _, lot_res0 = h.post_json(
                    "/api/lots",
                    {
                        "lot_code": "T5-LOT-DEF14",
                        "variety": "1718",
                        "active_variety": "1718",
                        "asset_type": "paddy_combine",
                        "quantity_qtl": 1000,
                        "buy_price_qtl": 4500,
                        "cluster": "aligarh",
                    },
                )
                self.assertEqual(st_l0, 200)
                self.assertIn(f"₹{bid_1718_14:,}", lot_res0["morning_brief"]["summary_lines"][0])
                self.assertEqual(
                    round(float(lot_res0["export_netback_by_variety"]["1718"]["max_safe_paddy_bid_inr"])),
                    bid_1718_14,
                )
                id_def = next(lt["id"] for lt in lot_res0["inventory_lots"] if lt["lot_code"] == "T5-LOT-DEF14")
                st_d0, _, del_res0 = h.delete_json(f"/api/lots/{id_def}?cluster=aligarh&variety=1718")
                self.assertEqual(st_d0, 200)
                self.assertIn(f"₹{bid_1718_14:,}", del_res0["morning_brief"]["summary_lines"][0])

                st_l, _, lot_res = h.post_json(
                    "/api/lots",
                    {
                        "lot_code": "T5-LOT-SYNC",
                        "variety": "1718",
                        "active_variety": "1121",
                        "asset_type": "paddy_combine",
                        "quantity_qtl": 1000,
                        "buy_price_qtl": 4500,
                        "cluster": "aligarh",
                        "moisture": 22.0,
                        "bardana": 0.0,
                    },
                )
                self.assertEqual(st_l, 200)
                self.assertEqual(lot_res["morning_brief"]["best_buy_variety"], "1121")
                self.assertIn("morning_brief_by_variety", lot_res)
                self.assertIn("export_netback_by_variety", lot_res)
                self.assertEqual(
                    round(float(lot_res["export_netback_by_variety"]["1121"]["max_safe_paddy_bid_inr"])),
                    bid_1121_22,
                )
                self.assertIn(f"₹{bid_1121_22:,}", lot_res["morning_brief"]["summary_lines"][0])

                created_id = next(lt["id"] for lt in lot_res["inventory_lots"] if lt["lot_code"] == "T5-LOT-SYNC")
                st_d, _, del_res = h.delete_json(
                    f"/api/lots/{created_id}?cluster=aligarh&variety=1121&moisture=22.0&bardana=0"
                )
                self.assertEqual(st_d, 200)
                self.assertEqual(del_res["morning_brief"]["best_buy_variety"], "1121")
                self.assertEqual(
                    round(float(del_res["export_netback_by_variety"]["1121"]["max_safe_paddy_bid_inr"])),
                    bid_1121_22,
                )
                self.assertIn(f"₹{bid_1121_22:,}", del_res["morning_brief"]["summary_lines"][0])

                # 6. Validation: invalid arbitrage/FOB params rejected cleanly with 400 on sync/ingest/lots
                for bad_field in (
                    {"moisture": 1e308},
                    {"moisture": True},
                    {"bardana": -1.0},
                    {"target_fob": 0.0},
                    {"freight_port": "Infinity"},
                ):
                    st_bad_s, _, _ = h.post_json("/api/sync-live", {"cluster": "aligarh", **bad_field})
                    self.assertEqual(st_bad_s, 400, f"Expected 400 on sync-live for {bad_field}")
                    st_bad_w, _, _ = h.post_json("/api/ingest-whatsapp", {"text": "hello", **bad_field})
                    self.assertEqual(st_bad_w, 400, f"Expected 400 on ingest-whatsapp for {bad_field}")
                    st_bad_l, _, _ = h.post_json("/api/lots", {"lot_code": "BAD-ARB", **bad_field})
                    self.assertEqual(st_bad_l, 400, f"Expected 400 on POST /api/lots for {bad_field}")

        # Verify frontend app.js has AbortController + sequence guard and forwards active arb/FOB params
        js_text = (REPO_ROOT / "frontend" / "app.js").read_text(encoding="utf-8")
        self.assertIn("crushAbortController", js_text)
        self.assertIn("crushSeq", js_text)
        self.assertIn("getActiveArbFobParams", js_text)
        self.assertIn("applyExportNetbackByVariety", js_text)
        self.assertIn("morning_brief_by_variety?.[state.variety]", js_text)
        self.assertIn("updateReverseFobBadges(cr.export_netback, { updateTopPill: false })", js_text)


if __name__ == "__main__":
    unittest.main()
