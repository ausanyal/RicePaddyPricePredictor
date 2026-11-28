"""
Milestone 2 Unit & Integration Tests:
  - Strictly Causal Walk-Forward OOS Forecasting & Adaptive Conformal Calibration
  - Real vs. Synthetic Data Separation, Stationary FX Feature & Confidence Honesty
  - Moisture Katoti & Bardana Arbitrage, Reverse Mundra FOB Parity & Sortex Rejection
  - Executive Morning Brief, Query Parameter Validation, Cache Immutability & Hardening
  - Parser extract_price_delta ISO date, percentage range, and 5-digit range edge cases
"""

from __future__ import annotations

import copy
import datetime as dt
import errno
import http.client
import json
import os
import socket
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from typing import Any, Dict, List
from unittest import mock

import backend.database as db_mod
import backend.server as srv_mod
from backend.database import get_connection, rebuild_database
from backend.forecaster import (
    REAL_DATA_SOURCES,
    SYNTHETIC_DATA_SOURCES,
    BoostedDepth2Ensemble,
    _compute_confidence_tier,
    build_feature_vector,
    build_full_intelligence_snapshot,
    compute_crush_margin,
    compute_mandi_arbitrage_table,
    compute_morning_brief,
    compute_reverse_export_parity,
    predict_ridge_one,
    solve_ridge_system,
    train_and_forecast_variety,
)
from backend.parser import extract_price_delta
from backend.server import BasmatiRequestHandler


def _make_synthetic_plus_real_rows(n_synth: int = 120, n_real: int = 45, seed_offset: float = 0.0) -> List[Dict[str, Any]]:
    start_d = dt.date(2026, 5, 1)
    rows: List[Dict[str, Any]] = []
    for i in range(n_synth + n_real):
        d = start_d + dt.timedelta(days=i)
        is_r = i >= n_synth
        wobble = ((i * 37) % 19 - 9) * (6.0 if is_r else 0.4)
        paddy = 4350.0 + seed_offset + 0.8 * i + wobble
        sella = 8600.0 + 1.2 * i + wobble * 1.4
        golden = 9350.0 + 1.3 * i + wobble * 1.5
        rows.append({
            "series_date": d.isoformat(),
            "variety": "1718",
            "paddy_combine_up": round(paddy, 1),
            "paddy_combine_bellwether": round(paddy + 165.0, 1),
            "rice_sella_up": round(sella, 1),
            "rice_golden_sella_up": round(golden, 1),
            "up_arrival_bags": 78000 - (i % 15) * 900,
            "exporter_deals": 2 + (i % 4),
            "sentiment_index": 0.25 if is_r else 0.05,
            "usd_inr": 89.5 + 0.02 * i,
            "ramadan_impulse": 0.15,
            "data_source": "whatsapp_direct" if is_r else "regime_backfill",
        })
    return rows


class M2ForecasterUnitTests(unittest.TestCase):
    def test_real_vs_synthetic_tags_and_legacy_symbols_preserved(self) -> None:
        self.assertIn("whatsapp_direct", REAL_DATA_SOURCES)
        self.assertIn("live_api_verified", REAL_DATA_SOURCES)
        self.assertIn("historical_api_grounded", REAL_DATA_SOURCES)
        self.assertIn("regime_backfill", SYNTHETIC_DATA_SOURCES)
        self.assertIn("historical_regime_backfill", SYNTHETIC_DATA_SOURCES)
        self.assertTrue(REAL_DATA_SOURCES.isdisjoint(SYNTHETIC_DATA_SOURCES))

        X = [[1.0, float(i), float(i * 2)] for i in range(1, 25)]
        y = [10.0 + 2.0 * i for i in range(1, 25)]
        w, m, s = solve_ridge_system(X, y, l2_penalty=1.0)
        pred, contribs = predict_ridge_one([1.0, 10.0, 20.0], w, m, s)
        self.assertAlmostEqual(sum(contribs), pred, places=6)
        gbdt = BoostedDepth2Ensemble(n_estimators=4, lr=0.2, min_leaf=4)
        gbdt.fit(X, y)
        self.assertIsInstance(gbdt.predict_one([1.0, 10.0, 20.0]), float)

    def test_fx_feature_is_stationary_shift_invariant(self) -> None:
        rows = _make_synthetic_plus_real_rows(60, 20)
        v1 = build_feature_vector(rows, len(rows) - 1, "paddy_combine_up", 14)
        shifted = copy.deepcopy(rows)
        for r in shifted:
            r["usd_inr"] = float(r["usd_inr"]) + 12.5
        v2 = build_feature_vector(shifted, len(shifted) - 1, "paddy_combine_up", 14)
        for a, b in zip(v1, v2):
            self.assertAlmostEqual(a, b, places=6)

    def test_strict_causality_future_perturbation_cannot_leak(self) -> None:
        rows_a = _make_synthetic_plus_real_rows(110, 40)
        rows_b = copy.deepcopy(rows_a)
        # Perturb ONLY the last 5 days (targets for s >= n - 5 - h)
        for i in range(len(rows_b) - 5, len(rows_b)):
            rows_b[i]["paddy_combine_up"] += 950.0
        cutoff_n = len(rows_a) - 5
        res_a = train_and_forecast_variety(rows_a[:cutoff_n], "1718")
        res_b = train_and_forecast_variety(rows_b[:cutoff_n], "1718")
        self.assertEqual(
            res_a["paddy_combine_up"]["horizons"]["14d"]["p50_base"],
            res_b["paddy_combine_up"]["horizons"]["14d"]["p50_base"],
        )

    def test_monotonic_conformal_widths_and_short_series_fallback(self) -> None:
        rows = _make_synthetic_plus_real_rows(120, 45)
        out = train_and_forecast_variety(rows, "1718")
        for ak in ("paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"):
            fobj = out[ak]
            ladder = fobj["horizon_ladder"]
            self.assertEqual([item["horizon_days"] for item in ladder], [1, 7, 14, 30, 60, 90])
            widths = [item["band_half_width_inr"] for item in ladder]
            for idx in range(len(widths)):
                self.assertGreaterEqual(widths[idx], 45.0)
                if idx > 0:
                    self.assertGreaterEqual(widths[idx], widths[idx - 1])
            h30 = fobj["horizons"]["30d"]
            self.assertAlmostEqual(
                sum(d["impact_inr"] for d in fobj["drivers"]),
                h30["delta_inr"],
                delta=0.5,
            )
            self.assertEqual(fobj["drivers"], fobj["drivers_30d"])
            self.assertEqual(fobj["backtest"]["90d"]["n_eval_real"], 0)
            self.assertEqual(fobj["backtest"]["90d"]["confidence_tier"], "Low")

        # Short series exercising end_i <= start_i + 5 fallback cleanly
        short_rows = _make_synthetic_plus_real_rows(40, 10)
        short_out = train_and_forecast_variety(short_rows, "1718")
        self.assertEqual(short_out["paddy_combine_up"]["backtest"]["90d"]["confidence_tier"], "Low")
        self.assertEqual(len(short_out["paddy_combine_up"]["daily_forecast_curve"]), 90)

    def test_confidence_tier_honesty_matrix(self) -> None:
        self.assertEqual(_compute_confidence_tier(0, 10.0, 80.0, 14)[0], "Low")
        self.assertEqual(_compute_confidence_tier(14, 10.0, 80.0, 14)[0], "Low")
        self.assertEqual(_compute_confidence_tier(80, -0.1, 80.0, 14)[0], "Low")
        self.assertEqual(_compute_confidence_tier(80, 10.0, 64.9, 14)[0], "Low")
        self.assertEqual(_compute_confidence_tier(59, 10.0, 80.0, 14)[0], "Moderate")
        self.assertEqual(_compute_confidence_tier(80, 4.9, 80.0, 14)[0], "Moderate")
        self.assertEqual(_compute_confidence_tier(80, 10.0, 95.0, 14)[0], "Moderate")
        self.assertEqual(_compute_confidence_tier(60, 5.0, 80.0, 14)[0], "High")

    def test_reverse_export_parity_is_exact_breakeven_inverse(self) -> None:
        ov = {"moisture_pct": 16.0, "bran_rate_kg": 24.0, "rejection_pct": 3.0}
        nb = compute_reverse_export_parity(
            "1718",
            paddy_price=4500.0,
            sella_price=8850.0,
            golden_price=9550.0,
            usd_inr=90.0,
            target_fob_usd_mt=1050.0,
            port_freight_inr=520.0,
            overrides=ov,
        )
        ex_mill = nb["implied_ex_mill_inr_qtl"]
        max_bid = nb["max_safe_paddy_bid_inr"]
        check_crush = compute_crush_margin("1718", max_bid, ex_mill, ex_mill, overrides=ov)
        best_margin = max(
            check_crush["sella"]["net_margin_per_qtl_paddy"],
            check_crush["golden_sella"]["net_margin_per_qtl_paddy"],
        )
        self.assertAlmostEqual(best_margin, 0.0, delta=0.5)

    def test_crush_rejection_pct_and_broken_rate_behavior(self) -> None:
        base = compute_crush_margin("1718", 4500.0, 8850.0, 9550.0)
        rej = compute_crush_margin("1718", 4500.0, 8850.0, 9550.0, {"rejection_pct": 5.0})
        self.assertLess(rej["golden_sella"]["head_rice_yield_kg"], base["golden_sella"]["head_rice_yield_kg"])
        self.assertLess(rej["golden_sella"]["net_margin_per_qtl_paddy"], base["golden_sella"]["net_margin_per_qtl_paddy"])

        brk_low = compute_crush_margin("1718", 4500.0, 8850.0, 9550.0, {"broken_rate": 32.0})
        brk_high = compute_crush_margin("1718", 4500.0, 8850.0, 9550.0, {"broken_rate": 45.0})
        self.assertGreater(brk_high["sella"]["brokens_rev"], brk_low["sella"]["brokens_rev"])

    def test_moisture_katoti_bardana_and_morning_brief_with_temp_db(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dbp = os.path.join(tmpdir, "m2_test.db")
            rebuild_database(force=True, db_path=dbp)
            conn = get_connection(dbp)
            try:
                r0 = compute_mandi_arbitrage_table(conn, "1718", "aligarh", moisture_pct=14.0, bardana_per_qtl=0.0)
                r1 = compute_mandi_arbitrage_table(conn, "1718", "aligarh", moisture_pct=16.5, bardana_per_qtl=60.0)
            finally:
                conn.close()

            self.assertEqual(r0[0]["moisture_katoti_inr"], 0.0)
            self.assertEqual(r0[0]["bardana_inr"], 0.0)
            self.assertGreater(r1[0]["moisture_katoti_inr"], 0.0)
            self.assertEqual(r1[0]["bardana_inr"], 60.0)
            self.assertEqual(r1[0]["landed_inr"], r1[0]["landed_mill_gate_qtl"])
            self.assertGreater(r1[0]["landed_inr"], r0[0]["landed_inr"] + 60.0)

            snap = build_full_intelligence_snapshot("aligarh", db_path=dbp)
            brief_nonempty = compute_morning_brief(snap["varieties"], snap["inventory_lots"], selected_variety="1121")
            self.assertEqual(brief_nonempty["best_buy_variety"], "1121")
            self.assertEqual(len(brief_nonempty["summary_lines"]), 3)

            brief_empty = compute_morning_brief(snap["varieties"], [], selected_variety=None)
            self.assertEqual(len(brief_empty["summary_lines"]), 3)
            self.assertIn(brief_empty["hold_vs_mill_action"], ("HOLD FOR 60D RALLY", "MILL INTO GOLDEN SELLA"))

    def test_extract_price_delta_iso_dates_percent_and_5digit_ranges(self) -> None:
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4500-4600 2026-11-27 MOISTURE 12-14%"), 0.0)
        self.assertEqual(extract_price_delta("1718 SELA 9500-10200 2026/11/27 MOISTURE 14.5-16.5%"), 0.0)
        self.assertEqual(extract_price_delta("1718 SELA 9500-10200+(40) 2026-11-27"), 40.0)
        self.assertEqual(extract_price_delta("1718 SELA 9500-10200-(30) MOISTURE 12-14%"), -30.0)
        # Unit-suffixed numeric ranges (MT / TONS / KG / QTL / BAGS) must not be misread as negative deltas
        self.assertEqual(extract_price_delta("1718 PADDY 4400-4550 10-12 MT"), 0.0)
        self.assertEqual(extract_price_delta("1718 PADDY 4400-4550 15-20 KG"), 0.0)
        self.assertEqual(extract_price_delta("1718 PADDY 4400-4550 10-12 TONS"), 0.0)
        self.assertEqual(extract_price_delta("1718 PADDY 4400-4550 5-10 QTL +(40)"), 40.0)
        self.assertEqual(extract_price_delta("1718 PADDY 4400-4550 15-20 kg -(30)"), -30.0)

    def test_crush_margin_zero_cost_no_zero_division(self) -> None:
        # Exact zero-cost cancellation (-239.80269262312256) and all-zero costs must never raise ZeroDivisionError
        res_cancel = compute_crush_margin("1718", -239.80269262312256, 8850.0, 9550.0)
        self.assertEqual(res_cancel["sella"]["net_margin_pct"], 0.0)
        res_zero = compute_crush_margin(
            "1718",
            0.0,
            8850.0,
            9550.0,
            overrides={
                "freight_qtl": 0.0,
                "packaging_qtl": 0.0,
                "sella_proc_cost": 0.0,
                "golden_sella_proc_cost": 0.0,
                "hold_months": 0.0,
            },
        )
        self.assertEqual(res_zero["sella"]["total_cost_per_qtl_paddy"], 0.0)
        self.assertEqual(res_zero["sella"]["net_margin_pct"], 0.0)
        self.assertEqual(res_zero["golden_sella"]["net_margin_pct"], 0.0)


class M2ApiValidationAndCacheTests(unittest.TestCase):
    def test_api_validation_and_cache_immutability(self) -> None:
        with tempfile.TemporaryDirectory() as tmpdir:
            dbp = os.path.join(tmpdir, "m2_srv.db")
            rebuild_database(force=True, db_path=dbp)

            orig_db = db_mod.DB_PATH
            orig_srv = srv_mod.DB_PATH
            db_mod.DB_PATH = dbp
            srv_mod.DB_PATH = dbp
            srv_mod._CACHED_BASE_SNAPSHOT = None
            srv_mod._CACHED_LIVE_FEEDS = {
                "synced_at": "2026-11-28T07:00:00Z",
                "refresh_mode": "cached",
                "usd_inr": 92.50,
                "sources": {},
            }
            srv_mod._LAST_LIVE_SYNC_AT = 1e12

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), BasmatiRequestHandler)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()

            try:
                use_socketpair = False
                try:
                    probe = http.client.HTTPConnection("127.0.0.1", port, timeout=5.0)
                    probe.request("GET", "/api/health")
                    probe.getresponse().read()
                    probe.close()
                except PermissionError as exc:
                    if exc.errno == errno.EPERM:
                        use_socketpair = True
                    else:
                        raise

                class _SockShim:
                    server_address = ("127.0.0.1", 0)
                    server_name = "127.0.0.1"
                    server_port = 0

                def req(method: str, path: str, body: Any = None):
                    raw_body = json.dumps(body).encode("utf-8") if body is not None else None
                    if not use_socketpair:
                        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=20.0)
                        try:
                            hdrs = {"Content-Type": "application/json"} if body is not None else {}
                            conn.request(method, path, body=raw_body, headers=hdrs)
                            resp = conn.getresponse()
                            return resp.status, json.loads(resp.read().decode("utf-8"))
                        finally:
                            conn.close()
                    client_sock, server_sock = socket.socketpair()
                    client_sock.settimeout(20.0)
                    server_sock.settimeout(20.0)
                    lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", "Connection: close"]
                    if raw_body is not None:
                        lines.append("Content-Type: application/json")
                        lines.append(f"Content-Length: {len(raw_body)}")
                    req_bytes = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + (raw_body or b"")

                    def _serve() -> None:
                        try:
                            BasmatiRequestHandler(server_sock, ("127.0.0.1", 0), _SockShim())
                        finally:
                            try:
                                server_sock.close()
                            except Exception:
                                pass

                    st = threading.Thread(target=_serve, daemon=True)
                    st.start()
                    try:
                        client_sock.sendall(req_bytes)
                        resp = http.client.HTTPResponse(client_sock)
                        resp.begin()
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                    finally:
                        client_sock.close()
                        st.join(timeout=20.0)

                # Populate cache with defaults
                st0, s0 = req("GET", "/api/intelligence?cluster=aligarh")
                self.assertEqual(st0, 200)
                cached_1718_arb_before = copy.deepcopy(srv_mod._CACHED_BASE_SNAPSHOT["varieties"]["1718"]["mandi_arbitrage"])
                cached_1718_nb_before = copy.deepcopy(srv_mod._CACHED_BASE_SNAPSHOT["varieties"]["1718"]["export_netback"])

                # Parameterized request must overlay without mutating _CACHED_BASE_SNAPSHOT
                st1, s1 = req(
                    "GET",
                    "/api/intelligence?cluster=bareilly&variety=1509&moisture=17.0&bardana=55&target_fob=1100&freight_port=600",
                )
                self.assertEqual(st1, 200)
                self.assertEqual(s1["morning_brief"]["best_buy_variety"], "1509")
                self.assertEqual(s1["varieties"]["1509"]["export_netback"]["target_fob_usd_mt"], 1100.0)
                self.assertEqual(s1["varieties"]["1509"]["export_netback"]["port_freight_inr"], 600.0)
                self.assertEqual(srv_mod._CACHED_BASE_SNAPSHOT["varieties"]["1718"]["mandi_arbitrage"], cached_1718_arb_before)
                self.assertEqual(srv_mod._CACHED_BASE_SNAPSHOT["varieties"]["1718"]["export_netback"], cached_1718_nb_before)

                # Malformed / non-finite GET query parameters -> HTTP 400
                for bad_qs in ("moisture=nan", "bardana=-10", "target_fob=abc", "freight_port=inf"):
                    st_bad, d_bad = req("GET", f"/api/intelligence?{bad_qs}")
                    self.assertEqual(st_bad, 400, f"Expected 400 for {bad_qs}, got {st_bad}")
                    self.assertIn("error", d_bad)

                # POST /api/lots NaN / Inf / bool rejection before clamping
                for bad_lot in (
                    {"quantity_qtl": "NaN"},
                    {"buy_price_qtl": "Infinity"},
                    {"moisture_pct": True},
                ):
                    st_l, d_l = req("POST", "/api/lots", bad_lot)
                    self.assertEqual(st_l, 400, f"Expected 400 for lot {bad_lot}, got {st_l}")
                    self.assertIn("error", d_l)

                # POST /api/crush-simulate top-level fields + NaN overrides rejection
                st_c_bad, d_c_bad = req("POST", "/api/crush-simulate", {"overrides": {"bran_rate_kg": "NaN"}})
                self.assertEqual(st_c_bad, 400)
                self.assertIn("error", d_c_bad)

                st_c_ok, d_c_ok = req(
                    "POST",
                    "/api/crush-simulate",
                    {
                        "variety": "1718",
                        "paddy_price": 4500,
                        "rice_yield_pct": 47.0,
                        "golden_yield_pct": 48.0,
                        "moisture_pct": 15.0,
                        "bardana_per_qtl": 55.0,
                        "bran_rate": 25.0,
                        "husk_rate": 6.0,
                        "broken_rate": 40.0,
                        "rejection_pct": 2.0,
                        "target_fob_usd_mt": 1060.0,
                        "port_freight_inr": 520.0,
                        "hold_days": 30.0,
                    },
                )
                self.assertEqual(st_c_ok, 200)
                self.assertIn("max_safe_paddy_bid_inr", d_c_ok)
                self.assertIn("headroom_inr", d_c_ok)
                self.assertEqual(d_c_ok["export_netback"]["target_fob_usd_mt"], 1060.0)

                # Challenger 1 regression: POST /api/crush-simulate negative / out-of-range domain bounds -> HTTP 400
                for bad_crush in (
                    {"paddy_price": -239.80269262312256},
                    {"paddy_price": -500},
                    {"sella_price": -500},
                    {"golden_price": -1},
                    {"hold_days": -30},
                    {"rice_yield_pct": -10},
                    {"rice_yield_pct": 120, "golden_yield_pct": 120},
                    {"moisture_pct": -1},
                    {"moisture_pct": 55},
                    {"rejection_pct": 105},
                    {"bardana_per_qtl": -5},
                    {"bran_rate": -1},
                    {"husk_rate": -1},
                    {"broken_rate": -1},
                    {"overrides": {"hold_months": -1}},
                    {"overrides": {"sella_head_pct": 120}},
                ):
                    st_cb, d_cb = req("POST", "/api/crush-simulate", bad_crush)
                    self.assertEqual(st_cb, 400, f"Expected 400 for {bad_crush}, got {st_cb}")
                    self.assertIn("error", d_cb)

                # Boundary valid crush inputs (paddy_price=0, sella_head_pct=0) remain HTTP 200
                st_c0, _ = req("POST", "/api/crush-simulate", {"paddy_price": 0, "overrides": {"sella_head_pct": 0.0}})
                self.assertEqual(st_c0, 200)

                # Challenger 2 regression: GET /api/intelligence moisture=14.0 / bardana continuity (no +107.4 jump)
                st_m0, s_m0 = req("GET", "/api/intelligence?variety=1718&moisture=14.0&bardana=0.0")
                st_m1, s_m1 = req("GET", "/api/intelligence?variety=1718&moisture=14.0&bardana=1.0")
                st_m2, s_m2 = req("GET", "/api/intelligence?variety=1718&moisture=14.01&bardana=0.0")
                st_b1, s_b1 = req("GET", "/api/intelligence?variety=1718&bardana=1.0")
                self.assertEqual((st_m0, st_m1, st_m2, st_b1), (200, 200, 200, 200))
                bid_m0 = s_m0["varieties"]["1718"]["export_netback"]["max_safe_paddy_bid_inr"]
                bid_m1 = s_m1["varieties"]["1718"]["export_netback"]["max_safe_paddy_bid_inr"]
                bid_m2 = s_m2["varieties"]["1718"]["export_netback"]["max_safe_paddy_bid_inr"]
                bid_def = s0["varieties"]["1718"]["export_netback"]["max_safe_paddy_bid_inr"]
                bid_b1 = s_b1["varieties"]["1718"]["export_netback"]["max_safe_paddy_bid_inr"]
                self.assertLess(bid_m1, bid_m0)
                self.assertAlmostEqual(bid_m0 - bid_m1, 1.0, delta=0.5)
                self.assertLessEqual(bid_m2, bid_m0)
                self.assertLess(bid_b1, bid_def)
                self.assertAlmostEqual(bid_def - bid_b1, 1.0, delta=0.5)

                # Challenger 3 regression: POST /api/lots moisture bounds -> HTTP 400, bad buy_date normalized to ISO
                for bad_moist in (-20, 999):
                    st_lm, d_lm = req("POST", "/api/lots", {"moisture_pct": bad_moist})
                    self.assertEqual(st_lm, 400, f"Expected 400 for moisture_pct={bad_moist}")
                    self.assertIn("error", d_lm)
                st_l_norm, d_l_norm = req(
                    "POST",
                    "/api/lots",
                    {
                        "lot_code": "M2-DATE-NORM",
                        "quantity_qtl": -50,
                        "buy_price_qtl": 500,
                        "buy_date": "not-a-date",
                    },
                )
                self.assertEqual(st_l_norm, 200)
                lot_norm = next(lt for lt in d_l_norm["inventory_lots"] if lt["lot_code"] == "M2-DATE-NORM")
                self.assertEqual(lot_norm["quantity_qtl"], 10.0)
                self.assertEqual(lot_norm["buy_price_qtl"], 1000.0)
                self.assertGreaterEqual(lot_norm["days_held"], 1)
                dt.date.fromisoformat(lot_norm["buy_date"])
            finally:
                httpd.shutdown()
                httpd.server_close()
                t.join(timeout=3.0)
                srv_mod._CACHED_BASE_SNAPSHOT = None
                srv_mod._CACHED_LIVE_FEEDS = None
                srv_mod._LAST_LIVE_SYNC_AT = 0.0
                db_mod.DB_PATH = orig_db
                srv_mod.DB_PATH = orig_srv


if __name__ == "__main__":
    unittest.main()
