"""
Offline-deterministic unit and integration tests for Milestone 1:
  - Pure-stdlib SSL CA resolution
  - Resilient multi-tier live & historical connectors + fallback provenance
  - Expanded MANDI_DIRECTORY & multi-format WhatsApp parser
  - Content-hash & natural-key deduplication
  - Contiguous daily calendar fill & SQLite live persistence
  - Grounded historical series & canonical data_source tags
  - Server TTL auto-refresh, POST /api/sync-live persistence/retrain, dynamic dates
"""

from __future__ import annotations

import datetime as dt
import errno
import http.client
import json
import os
import socket
import ssl
import tempfile
import threading
import time
import unittest
import urllib.error
from http.server import ThreadingHTTPServer
from unittest import mock

import backend.server as server_mod
from backend import live_sources
from backend.database import (
    get_connection,
    ingest_live_whatsapp_text,
    persist_live_market_updates,
    rebuild_database,
)
from backend.forecaster import build_full_intelligence_snapshot
from backend.historical_scraper import build_continuous_western_up_series
from backend.parser import (
    MANDI_DIRECTORY,
    extract_price_delta,
    match_mandi,
    parse_whatsapp_corpus,
    parse_whatsapp_date,
)


class M1LiveDataTests(unittest.TestCase):
    def test_ssl_context_resolution_ignores_broken_ssl_cert_file(self):
        with mock.patch.dict(os.environ, {"SSL_CERT_FILE": "/nonexistent/broken-cert.pem"}):
            ctx = live_sources.build_ssl_context()
            self.assertIsInstance(ctx, ssl.SSLContext)
            self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
            for c in live_sources.build_ssl_contexts():
                self.assertEqual(c.verify_mode, ssl.CERT_REQUIRED)

    def test_live_sources_all_live_and_graceful_fallback(self):
        today_str = dt.date.today().isoformat()
        er_payload = json.dumps({
            "result": "success",
            "time_last_update_unix": 1795824000,
            "rates": {"INR": 93.15},
        })
        weather_payload = json.dumps({
            "current": {"relative_humidity_2m": 51},
            "daily": {
                "time": [
                    (dt.date.today() - dt.timedelta(days=1)).isoformat(),
                    today_str,
                    (dt.date.today() + dt.timedelta(days=1)).isoformat(),
                ],
                "temperature_2m_max": [27.0, 28.2, 27.5],
                "temperature_2m_min": [13.0, 14.1, 13.8],
                "precipitation_sum": [0.0, 1.2, 6.0],
            },
        })
        data_gov_payload = json.dumps({
            "records": [
                {
                    "state": "Uttar Pradesh",
                    "district": "Aligarh",
                    "market": "Khair",
                    "commodity": "Paddy(Dhan)(Basmati)",
                    "variety": "1718 Combine",
                    "min_price": "4550",
                    "max_price": "4750",
                    "modal_price": "4680",
                    "arrival_date": "28/11/2026",
                }
            ]
        })
        sntc_html = """
        <table>
          <tr><td>Pusa 1718</td><td>Golden Sella</td><td>₹ 9650 - 9750</td></tr>
          <tr><td>Pusa 1121</td><td>Sella</td><td>₹ 9500 - 9650</td></tr>
        </table>
        """

        def fake_get(url: str, timeout_sec: float = 3.0, headers=None) -> str:
            if "open.er-api.com" in url:
                return er_payload
            if "api.open-meteo.com" in url:
                return weather_payload
            if "api.data.gov.in" in url:
                return data_gov_payload
            if "sntcgroup.com" in url:
                return sntc_html
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch.dict(os.environ, {"DATA_GOV_API_KEY": "demo_key"}):
            with mock.patch.object(live_sources, "http_get_text", side_effect=fake_get):
                bundle = live_sources.sync_all_live_sources(timeout_sec=2.0, refresh_mode="manual")

        feeds = bundle["feeds"]
        self.assertEqual(feeds["refresh_mode"], "manual")
        self.assertEqual(feeds["usd_inr"], 93.15)
        for src_key in ("fx", "weather", "mandi_public", "sntc"):
            meta = feeds["sources"][src_key]
            self.assertEqual(meta["status"], "live", f"{src_key} expected live, got {meta}")
            self.assertIsNone(meta["error"])
            self.assertGreater(meta["records_count"], 0)
            self.assertTrue(meta["synced_at"])
            self.assertTrue(meta["as_of_date"])

        self.assertEqual(len(bundle["fetched_paddy_quotes"]), 1)
        self.assertEqual(bundle["fetched_paddy_quotes"][0]["mandi_code"], "KHAIR")
        self.assertEqual(bundle["fetched_paddy_quotes"][0]["variety"], "1718")
        self.assertEqual(bundle["fetched_paddy_quotes"][0]["harvest_type"], "COMBINED")
        self.assertEqual(len(bundle["fetched_rice_quotes"]), 2)
        self.assertEqual(feeds["sntc_benchmarks"]["1718"]["GOLDEN_SELLA"], 9700.0)

        # Fallback path when all upstream requests fail
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("DATA_GOV_API_KEY", None)
            with mock.patch.object(
                live_sources,
                "http_get_text",
                side_effect=urllib.error.URLError("SSL failed"),
            ):
                fb = live_sources.sync_all_live_sources(
                    timeout_sec=1.5,
                    refresh_mode="ttl_auto",
                    fallback_fx=92.99,
                    fallback_fx_date="2026-11-27",
                )

        fb_sources = fb["feeds"]["sources"]
        self.assertEqual(fb_sources["fx"]["status"], "cached_fallback")
        self.assertIn("SSL failed", fb_sources["fx"]["error"])
        self.assertEqual(fb["fx_rate"], 92.99)
        self.assertEqual(fb_sources["weather"]["status"], "cached_fallback")
        self.assertIn("SSL failed", fb_sources["weather"]["error"])
        self.assertEqual(fb_sources["mandi_public"]["status"], "unavailable")
        self.assertIn("DATA_GOV_API_KEY", fb_sources["mandi_public"]["error"])
        self.assertEqual(fb_sources["sntc"]["status"], "cached_fallback")
        self.assertIn("SSL failed", fb_sources["sntc"]["error"])

    def test_historical_fx_forward_fill_and_weather_era5_bridge(self):
        hist_fx_json = json.dumps({
            "rates": {
                "2026-11-20": {"INR": 92.40},
                "2026-11-23": {"INR": 92.75},
            }
        })
        today = dt.date.today()
        archive_day = (today - dt.timedelta(days=7)).isoformat()
        recent_day = (today - dt.timedelta(days=2)).isoformat()
        archive_json = json.dumps({
            "daily": {
                "time": [archive_day],
                "temperature_2m_max": [26.0],
                "temperature_2m_min": [12.5],
                "precipitation_sum": [0.0],
                "relative_humidity_2m_mean": [55.0],
            }
        })
        forecast_json = json.dumps({
            "current": {"relative_humidity_2m": 58},
            "daily": {
                "time": [recent_day, today.isoformat()],
                "temperature_2m_max": [25.5, 25.0],
                "temperature_2m_min": [12.0, 11.8],
                "precipitation_sum": [2.4, 0.0],
            },
        })

        def fake_hist(url: str, timeout_sec: float = 8.0, headers=None) -> str:
            if "api.frankfurter.app" in url:
                return hist_fx_json
            if "archive-api.open-meteo.com" in url:
                return archive_json
            if "api.open-meteo.com" in url:
                return forecast_json
            raise AssertionError(f"Unexpected URL: {url}")

        with mock.patch.object(live_sources, "http_get_text", side_effect=fake_hist):
            fx_map = live_sources.fetch_historical_fx("2026-11-20", "2026-11-23")
            w_map = live_sources.fetch_historical_weather(archive_day, today.isoformat())

        self.assertEqual(fx_map["2026-11-20"], 92.40)
        self.assertEqual(fx_map["2026-11-21"], 92.40)  # Saturday forward-filled
        self.assertEqual(fx_map["2026-11-22"], 92.40)  # Sunday forward-filled
        self.assertEqual(fx_map["2026-11-23"], 92.75)
        self.assertIn(archive_day, w_map)
        self.assertIn(recent_day, w_map)
        self.assertEqual(w_map[archive_day]["humidity_pct"], 55.0)
        self.assertEqual(w_map[recent_day]["rain_mm"], 2.4)

    def test_parser_expanded_mandis_and_multi_format_timestamps(self):
        for code in ("MAINPURI", "SAHARANPUR", "SHAMLI", "MUZAFFARNAGAR", "MEERUT", "PILIBHIT"):
            self.assertIn(code, MANDI_DIRECTORY)
            self.assertEqual(MANDI_DIRECTORY[code]["state"], "UP")
            self.assertEqual(MANDI_DIRECTORY[code]["is_western_up"], 1)
            self.assertIn("aligarh", MANDI_DIRECTORY[code]["dist_km"])

        sample = """28/11/26, 23:15 - +91 90000 00001: *MAINPURI*
1718 PADDY COMBINED 4510-4690+(30)
FRESH ARRIVAL 9000 BAGS

[29/11/26, 10:05:12] Broker Two: *SAHARANPUR MANDI*
1121 PADDY HATH 4950-5150
FRESH ARRIVAL 7000 BAGS

\u200e[30/11/2026, 2:45:00 PM] Broker Three: *PILIBHIT*
1509 PADDY COMBINED 4250-4410
"""
        parsed = parse_whatsapp_corpus(sample)
        self.assertEqual(len(parsed["paddy_quotes"]), 3)
        by_mandi = {q["mandi_code"]: q for q in parsed["paddy_quotes"]}
        self.assertEqual(by_mandi["MAINPURI"]["quote_date"], "2026-11-28")
        self.assertEqual(by_mandi["MAINPURI"]["harvest_type"], "COMBINED")
        self.assertEqual(by_mandi["SAHARANPUR"]["quote_date"], "2026-11-29")
        self.assertEqual(by_mandi["SAHARANPUR"]["harvest_type"], "HATH")
        self.assertEqual(by_mandi["PILIBHIT"]["quote_date"], "2026-11-30")

        # Raw untimestamped text fallback uses today's date (never 2026-11-27)
        raw_parsed = parse_whatsapp_corpus("*MEERUT MANDI*\n1718 PADDY COMBINED 4600-4720")
        self.assertEqual(len(raw_parsed["paddy_quotes"]), 1)
        self.assertEqual(raw_parsed["paddy_quotes"][0]["quote_date"], dt.date.today().isoformat())
        self.assertEqual(parse_whatsapp_date("invalid", "no date"), dt.date.today().isoformat())

    def test_whatsapp_ingestion_content_hash_dedup(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_db = os.path.join(tmpdir, "dedup.db")
            rebuild_database(force=True, db_path=test_db)

            msg = (
                "29/11/26, 1:10 pm - Broker: *ALIGARH MANDI-UP*\n"
                "1718 PADDY COMBINED 4620-4780+(50)\n"
                "FRESH ARRIVAL 12000 BAGS"
            )
            first = ingest_live_whatsapp_text(msg, db_path=test_db)
            self.assertEqual(first["paddy_extracted"], 1)
            self.assertFalse(first["duplicate_skipped"])

            conn = get_connection(test_db)
            cnt_after_first = conn.execute("SELECT COUNT(*) AS c FROM paddy_quotes").fetchone()["c"]
            conn.close()

            second = ingest_live_whatsapp_text(msg, db_path=test_db)
            self.assertEqual(second["paddy_extracted"], 0)
            self.assertTrue(second["duplicate_skipped"])

            conn = get_connection(test_db)
            cnt_after_second = conn.execute("SELECT COUNT(*) AS c FROM paddy_quotes").fetchone()["c"]
            conn.close()
            self.assertEqual(cnt_after_first, cnt_after_second)

    def test_contiguous_daily_calendar_fill_and_live_persistence(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_db = os.path.join(tmpdir, "contiguous.db")
            rebuild_database(force=True, db_path=test_db)

            sync_bundle = {
                "fetched_paddy_quotes": [
                    {
                        "quote_date": "2026-12-02",
                        "mandi_code": "MAINPURI",
                        "mandi_name": "Mainpuri Mandi",
                        "state": "UP",
                        "region": "Western UP",
                        "is_western_up": 1,
                        "variety": "1718",
                        "harvest_type": "COMBINED",
                        "crop_age": "NEW",
                        "min_price": 4620.0,
                        "max_price": 4760.0,
                        "modal_price": 4706.8,
                        "price_change": 0.0,
                        "arrival_bags": 11000,
                        "quality_note": "Agmarknet Official APMC Modal",
                        "source": "agmarknet_data_gov",
                    }
                ],
                "fetched_rice_quotes": [],
                "fx_rate": 93.45,
                "fx_date": "2026-12-02",
                "fx_is_live": True,
                "weather_date": "2026-12-02",
                "weather_is_live": True,
            }
            pstats = persist_live_market_updates(sync_bundle, db_path=test_db)
            self.assertTrue(pstats["data_changed"])
            self.assertEqual(pstats["new_paddy_quotes"], 1)

            conn = get_connection(test_db)
            for var in ("1718", "1121", "1509"):
                rows = conn.execute(
                    "SELECT series_date, data_source FROM daily_master_series WHERE variety = ? ORDER BY series_date ASC",
                    (var,),
                ).fetchall()
                dates = [r["series_date"] for r in rows]
                gaps = [
                    (dates[i], dates[i + 1])
                    for i in range(len(dates) - 1)
                    if (dt.date.fromisoformat(dates[i + 1]) - dt.date.fromisoformat(dates[i])).days != 1
                ]
                self.assertEqual(gaps, [], f"Found gaps in {var}: {gaps}")
                src_map = {r["series_date"]: r["data_source"] for r in rows}
                self.assertEqual(src_map["2026-11-29"], "regime_backfill")
                self.assertEqual(src_map["2026-12-02"], "live_api_verified")
            conn.close()

            snap = build_full_intelligence_snapshot("aligarh", db_path=test_db)
            self.assertEqual(snap["as_of_market_date"], "2026-12-02")
            arb_mandis = {m["mandi_code"]: m for m in snap["varieties"]["1718"]["mandi_arbitrage"]}
            self.assertIn("MAINPURI", arb_mandis)
            self.assertEqual(arb_mandis["MAINPURI"]["quote_date"], "2026-12-02")

    def test_historical_grounding_and_canonical_data_source_tags(self):
        paddy = [
            {
                "quote_date": "2026-11-29",
                "mandi_code": "KHAIR",
                "mandi_name": "Khair Mandi",
                "state": "UP",
                "region": "Western UP",
                "is_western_up": 1,
                "variety": "1718",
                "harvest_type": "COMBINED",
                "crop_age": "NEW",
                "min_price": 4650.0,
                "max_price": 4800.0,
                "modal_price": 4743.0,
                "price_change": 0.0,
                "arrival_bags": 14000,
                "quality_note": "FAQ Standard",
                "source": "whatsapp_export",
            },
            {
                "quote_date": "2026-11-30",
                "mandi_code": "KHAIR",
                "mandi_name": "Khair Mandi",
                "state": "UP",
                "region": "Western UP",
                "is_western_up": 1,
                "variety": "1718",
                "harvest_type": "COMBINED",
                "crop_age": "NEW",
                "min_price": 4680.0,
                "max_price": 4820.0,
                "modal_price": 4766.8,
                "price_change": 0.0,
                "arrival_bags": 12000,
                "quality_note": "Agmarknet",
                "source": "agmarknet_data_gov",
            },
        ]
        hist_fx = {"2024-06-10": 83.52, "2026-11-29": 93.20}
        hist_mandi = {"2024-06-10": {"1718": 4010.0}}

        panel = build_continuous_western_up_series(
            paddy,
            [],
            [],
            historical_fx=hist_fx,
            historical_mandi=hist_mandi,
        )
        by_key = {(r["series_date"], r["variety"]): r for r in panel}
        self.assertEqual(by_key[("2024-06-10", "1718")]["data_source"], "historical_api_grounded")
        self.assertEqual(by_key[("2024-06-10", "1718")]["paddy_combine_up"], 4010.0)
        self.assertEqual(by_key[("2024-06-10", "1718")]["usd_inr"], 83.52)
        self.assertEqual(by_key[("2024-06-10", "1121")]["data_source"], "regime_backfill")
        self.assertEqual(by_key[("2026-11-28", "1718")]["data_source"], "regime_backfill")
        self.assertEqual(by_key[("2026-11-29", "1718")]["data_source"], "whatsapp_direct")
        self.assertEqual(by_key[("2026-11-30", "1718")]["data_source"], "live_api_verified")
        # Nov-27 SNTC anchor must NOT overwrite 2026-11-30
        self.assertNotEqual(by_key[("2026-11-30", "1718")]["data_source"], "whatsapp_plus_sntc_verified")

    def test_server_ttl_auto_refresh_sync_live_retrain_and_lots_default_date(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            test_db = os.path.join(tmpdir, "server_test.db")
            rebuild_database(force=True, db_path=test_db)

            call_counter = {"n": 0}

            def fake_sync(timeout_sec=2.5, refresh_mode="manual", db_stats=None, **kwargs):
                call_counter["n"] += 1
                n = call_counter["n"]
                q_date = "2026-11-28" if n == 1 else "2026-11-29"
                fx_val = 93.10 if n == 1 else 93.40
                return {
                    "feeds": {
                        "synced_at": "2026-11-28T07:00:00Z",
                        "refresh_mode": refresh_mode,
                        "sources": {
                            "fx": {"status": "live", "synced_at": "2026-11-28T07:00:00Z", "as_of_date": q_date, "detail": "er-api", "error": None, "records_count": 1},
                            "weather": {"status": "live", "synced_at": "2026-11-28T07:00:00Z", "as_of_date": q_date, "detail": "open-meteo", "error": None, "records_count": 7},
                            "mandi_public": {"status": "live", "synced_at": "2026-11-28T07:00:00Z", "as_of_date": q_date, "detail": "agmarknet", "error": None, "records_count": 1},
                            "sntc": {"status": "cached_fallback", "synced_at": "2026-11-28T07:00:00Z", "as_of_date": "2026-11-27", "detail": "cached", "error": "login required", "records_count": 3},
                            "whatsapp_local": {"status": "cached_fallback", "synced_at": "2026-11-28T07:00:00Z", "as_of_date": "2026-11-27", "detail": "seed", "error": None, "records_count": 4457},
                        },
                        "usd_inr": fx_val,
                        "weather_summary": {"temp_max_c": 26.5, "temp_min_c": 13.0, "rain_next_7d_mm": 0.0, "humidity_pct": 52},
                        "sntc_benchmarks": {},
                        "weather": {"temp_max_c": 26.5, "temp_min_c": 13.0, "rain_next_7d_mm": 0.0, "humidity_pct": 52, "status": "live_open_meteo"},
                        "fx": {"status": "live_er_api", "usd_inr": fx_val, "as_of_date": q_date, "note": "live"},
                        "sntc_live": {"status": "cached_snapshot", "quotes_found": 3, "benchmarks": {}},
                    },
                    "fetched_paddy_quotes": [
                        {
                            "quote_date": q_date,
                            "mandi_code": "KHAIR",
                            "mandi_name": "Khair Mandi",
                            "state": "UP",
                            "region": "Western UP",
                            "is_western_up": 1,
                            "variety": "1718",
                            "harvest_type": "COMBINED",
                            "crop_age": "NEW",
                            "min_price": 4650.0,
                            "max_price": 4810.0,
                            "modal_price": 4750.0 + (n * 20.0),
                            "price_change": 0.0,
                            "arrival_bags": 12000,
                            "quality_note": "Agmarknet Official APMC Modal",
                            "source": "agmarknet_data_gov",
                        }
                    ],
                    "fetched_rice_quotes": [],
                    "fx_rate": fx_val,
                    "fx_date": q_date,
                    "fx_is_live": True,
                    "weather_date": q_date,
                    "weather_is_live": True,
                    "mandi_is_live": True,
                    "sntc_is_live": False,
                }

            orig_db = server_mod.DB_PATH
            orig_snap = server_mod._CACHED_BASE_SNAPSHOT
            orig_feeds = server_mod._CACHED_LIVE_FEEDS
            orig_sync_at = server_mod._LAST_LIVE_SYNC_AT
            orig_ttl = server_mod.LIVE_SYNC_TTL_SECONDS

            httpd = ThreadingHTTPServer(("127.0.0.1", 0), server_mod.BasmatiRequestHandler)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()

            use_socketpair = False
            try:
                probe = http.client.HTTPConnection("127.0.0.1", port, timeout=5)
                probe.request("GET", "/api/health")
                probe.getresponse().read()
                probe.close()
            except PermissionError as exc:
                if exc.errno == errno.EPERM:
                    use_socketpair = True
                else:
                    raise

            class _ShimServer:
                server_name = "127.0.0.1"
                server_port = port

            def _http_status_json(method: str, path: str, payload=None):
                body = json.dumps(payload).encode("utf-8") if payload is not None else None
                hdrs = {"Content-Type": "application/json"} if payload is not None else {}
                if not use_socketpair:
                    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=15)
                    try:
                        conn.request(method, path, body=body, headers=hdrs)
                        resp = conn.getresponse()
                        return resp.status, json.loads(resp.read().decode("utf-8"))
                    finally:
                        conn.close()

                csock, ssock = socket.socketpair()
                csock.settimeout(15)
                ssock.settimeout(15)
                lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{port}", "Connection: close"]
                if body is not None:
                    lines.append(f"Content-Length: {len(body)}")
                    lines.append("Content-Type: application/json")
                req_bytes = ("\r\n".join(lines) + "\r\n\r\n").encode("utf-8") + (body or b"")

                def _serve():
                    try:
                        server_mod.BasmatiRequestHandler(ssock, ("127.0.0.1", 0), _ShimServer())
                    finally:
                        ssock.close()

                st = threading.Thread(target=_serve, daemon=True)
                st.start()
                try:
                    csock.sendall(req_bytes)
                    resp = http.client.HTTPResponse(csock)
                    resp.begin()
                    return resp.status, json.loads(resp.read().decode("utf-8"))
                finally:
                    csock.close()
                    st.join(timeout=15)

            def _http_json(method: str, path: str, payload=None):
                _, data = _http_status_json(method, path, payload=payload)
                return data

            try:
                server_mod.DB_PATH = test_db
                server_mod._CACHED_BASE_SNAPSHOT = None
                server_mod._CACHED_LIVE_FEEDS = None
                server_mod._LAST_LIVE_SYNC_AT = 0.0
                server_mod.LIVE_SYNC_TTL_SECONDS = 1200

                with mock.patch.object(server_mod, "sync_all_live_sources", side_effect=fake_sync):
                    # 1. GET /api/intelligence?refresh=1 -> manual sync + DB persistence
                    snap1 = _http_json("GET", "/api/intelligence?cluster=aligarh&refresh=1")
                    self.assertEqual(snap1["latest_market_date"], "2026-11-28")
                    self.assertEqual(snap1["live_feeds"]["refresh_mode"], "manual")
                    self.assertEqual(snap1["cluster"]["id"], "aligarh")
                    self.assertEqual(len(snap1["mandi_clusters"]), 4)
                    self.assertEqual(call_counter["n"], 1)

                    # 2. Immediate GET /api/intelligence within TTL -> cached mode
                    snap2 = _http_json("GET", "/api/intelligence?cluster=bulandshahr")
                    self.assertEqual(snap2["live_feeds"]["refresh_mode"], "cached")
                    self.assertEqual(snap2["cluster"]["id"], "bulandshahr")
                    self.assertEqual(call_counter["n"], 1)

                    # 3. POST /api/sync-live -> persists new quote, sets retrained=True, advances latest_market_date
                    sync_res = _http_json("POST", "/api/sync-live", {"cluster": "aligarh"})
                    self.assertTrue(sync_res["retrained"])
                    self.assertTrue(sync_res["persistence"]["data_changed"])
                    self.assertEqual(sync_res["snapshot"]["latest_market_date"], "2026-11-29")
                    self.assertEqual(call_counter["n"], 2)

                    # 4. POST /api/lots without buy_date -> defaults to dt.date.today().isoformat()
                    lot_res = _http_json("POST", "/api/lots", {"lot_code": "LOT-M1", "variety": "1718", "quantity_qtl": 500, "buy_price_qtl": 4600})
                    self.assertTrue(lot_res["ok"])
                    lot_m1 = next(x for x in lot_res["inventory_lots"] if x["lot_code"] == "LOT-M1")
                    self.assertEqual(lot_m1["buy_date"], dt.date.today().isoformat())

                    # 5. Malformed numeric fields in POST /api/lots & POST /api/crush-simulate return HTTP 400 JSON
                    st_bad_lot, err_lot = _http_status_json("POST", "/api/lots", {"quantity_qtl": "not_a_number"})
                    self.assertEqual(st_bad_lot, 400)
                    self.assertIn("error", err_lot)

                    st_bad_crush, err_crush = _http_status_json("POST", "/api/crush-simulate", {"paddy_price": "invalid"})
                    self.assertEqual(st_bad_crush, 400)
                    self.assertIn("error", err_crush)

                    # 6. Concurrent TTL expiry deduplication: 2 simultaneous requests trigger only 1 upstream sync
                    sync_entered = threading.Event()
                    release_sync = threading.Event()
                    before_concurrent = call_counter["n"]

                    def slow_sync(timeout_sec=2.5, refresh_mode="manual", db_stats=None, **kwargs):
                        sync_entered.set()
                        release_sync.wait(timeout=5)
                        return fake_sync(timeout_sec=timeout_sec, refresh_mode=refresh_mode, db_stats=db_stats, **kwargs)

                    with mock.patch.object(server_mod, "sync_all_live_sources", side_effect=slow_sync):
                        server_mod._LAST_LIVE_SYNC_AT = time.monotonic() - (server_mod.LIVE_SYNC_TTL_SECONDS + 10)
                        results = []

                        def _req_worker():
                            results.append(_http_status_json("GET", "/api/intelligence?cluster=aligarh&refresh=0"))

                        t1 = threading.Thread(target=_req_worker)
                        t2 = threading.Thread(target=_req_worker)
                        t1.start()
                        self.assertTrue(sync_entered.wait(timeout=5))
                        t2.start()
                        time.sleep(0.05)
                        release_sync.set()
                        t1.join(timeout=15)
                        t2.join(timeout=15)

                        self.assertEqual(len(results), 2)
                        self.assertTrue(all(st == 200 for st, _ in results))
                        self.assertEqual(call_counter["n"] - before_concurrent, 1)
            finally:
                httpd.shutdown()
                httpd.server_close()
                server_mod.DB_PATH = orig_db
                server_mod._CACHED_BASE_SNAPSHOT = orig_snap
                server_mod._CACHED_LIVE_FEEDS = orig_feeds
                server_mod._LAST_LIVE_SYNC_AT = orig_sync_at
                server_mod.LIVE_SYNC_TTL_SECONDS = orig_ttl

    def test_extract_price_delta_range_vs_genuine_deltas(self):
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4400-4550"), 0.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4400 - 4550"), 0.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700+(40)"), 40.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700-(30)"), -30.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700 +50"), 50.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700 -25"), -25.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700 (+40)"), 40.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700 (-30)"), -30.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700(-20)"), -20.0)
        self.assertEqual(extract_price_delta("1718 PADDY COMBINED 4520-4700+(0)"), 0.0)
        self.assertEqual(extract_price_delta("DP-1401 PADDY 4400-4550"), 0.0)

    def test_parser_2027_year_token_bare_header_and_bilaspur_up_routing(self):
        # 2027 year token must not corrupt min_price / modal_price while 2000 remains valid
        parsed_2027 = parse_whatsapp_corpus(
            "*KHAIR MANDI*\nDATED 15/01/2027\n1509 PADDY COMBINED (2027) 3100-3200"
        )
        self.assertEqual(len(parsed_2027["paddy_quotes"]), 1)
        q2027 = parsed_2027["paddy_quotes"][0]
        self.assertEqual(q2027["min_price"], 3100.0)
        self.assertEqual(q2027["max_price"], 3200.0)
        self.assertEqual(q2027["modal_price"], 3162.0)

        parsed_2000 = parse_whatsapp_corpus("*KHAIR MANDI*\n1509 PADDY COMBINED 2000-2200")
        self.assertEqual(parsed_2000["paddy_quotes"][0]["min_price"], 2000.0)

        # Bare *PILIBHIT* header with COMBINED (without literal PADDY)
        parsed_bare = parse_whatsapp_corpus(
            "[29/11/26, 09:00:00] Broker F: *PILIBHIT*\n1718 COMBINED 4480-4590"
        )
        self.assertEqual(len(parsed_bare["paddy_quotes"]), 1)
        self.assertEqual(parsed_bare["paddy_quotes"][0]["mandi_code"], "PILIBHIT")
        self.assertEqual(parsed_bare["paddy_quotes"][0]["harvest_type"], "COMBINED")
        self.assertEqual(parsed_bare["paddy_quotes"][0]["price_change"], 0.0)

        # Bilaspur Uttar Pradesh -> BILASPUR_UP; Bilaspur CG / bare -> None
        self.assertEqual(match_mandi("Bilaspur Uttar Pradesh")[0], "BILASPUR_UP")
        self.assertEqual(match_mandi("Bilaspur UP")[0], "BILASPUR_UP")
        self.assertIsNone(match_mandi("*BILASPUR CG*"))
        self.assertIsNone(match_mandi("*BILASPUR (CHHATTISGARH)*"))
        self.assertIsNone(match_mandi("*BILASPUR*"))

    def test_data_gov_rejects_basmati_rice_and_sntc_parses_comma_prices(self):
        dg_rejected = live_sources._parse_data_gov_records([
            {
                "commodity": "Basmati Rice",
                "variety": "1718",
                "market": "Khair",
                "state": "Uttar Pradesh",
                "min_price": 8800,
                "max_price": 9000,
                "modal_price": 8900,
                "arrival_date": "28/11/2026",
            },
            {
                "commodity": "Paddy(Dhan)(Basmati)",
                "variety": "1718",
                "market": "Khair",
                "state": "Uttar Pradesh",
                "min_price": 7500,
                "max_price": 7800,
                "modal_price": 7650,
                "arrival_date": "28/11/2026",
            },
        ])
        self.assertEqual(dg_rejected, [])

        dg_bilaspur = live_sources._parse_data_gov_records([
            {
                "commodity": "Paddy(Dhan)(Basmati)",
                "variety": "1718",
                "market": "Bilaspur",
                "state": "Uttar Pradesh",
                "min_price": 4400,
                "max_price": 4500,
                "modal_price": 4450,
                "arrival_date": "28/11/2026",
            }
        ])
        self.assertEqual(len(dg_bilaspur), 1)
        self.assertEqual(dg_bilaspur[0]["mandi_code"], "BILASPUR_UP")

        pm, rq = live_sources._parse_sntc_html(
            "<tr><td>1718 Golden Sella</td><td>₹9,650 - ₹9,750</td></tr>"
            "<tr><td>1121 Steam</td><td>Rs. 10,850 - 11,000</td></tr>"
        )
        self.assertEqual(len(rq), 2)
        self.assertEqual(pm["1718"]["GOLDEN_SELLA"], 9700.0)
        self.assertEqual(pm["1121"]["STEAM"], 10925.0)


if __name__ == "__main__":
    unittest.main()
