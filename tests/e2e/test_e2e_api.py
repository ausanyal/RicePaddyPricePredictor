"""
Opaque-Box E2E API & Domain Verification Suite for DhanyaQuant UP (PaddyRicePredictor).

Derived strictly from ORIGINAL_REQUEST.md (R1-R5) and PROJECT.md Interface Contracts.
Uses 100% Python 3.9+ standard library with complete DB & server isolation:
  - Ephemeral SQLite database in tempfile.TemporaryDirectory()
  - Direct ThreadingHTTPServer(("127.0.0.1", 0), BasmatiRequestHandler) binding
  - Real http.client.HTTPConnection over 127.0.0.1:<port> (with socketpair fallback
    only if loopback connect() raises PermissionError/EPERM inside restricted sandboxes)
  - Network-boundary mocking via unittest.mock.patch("urllib.request.urlopen")

Modes:
  - Default (`python3 -m unittest discover -s tests -v`):
      Runs all V1+V2 baseline & contract checks (must pass 100%).
  - Strict V2 Gate (`PADDY_E2E_STRICT_V2=1 python3 -m unittest discover -s tests -v`):
      Runs 100% of assertions including V2-only M1-M3 contract checks (zero skips).
"""

from __future__ import annotations

import datetime as dt
import errno
import http.client
import json
import os
import shutil
import socket
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
from http.server import ThreadingHTTPServer
from typing import Any, Dict, List, Optional, Tuple
from unittest import mock

import backend.database as db_mod
import backend.server as srv_mod
from backend.database import rebuild_database
from backend.server import BasmatiRequestHandler

STRICT_V2 = os.environ.get("PADDY_E2E_STRICT_V2") == "1"

_MODULE_TMPDIR: Optional[tempfile.TemporaryDirectory] = None
_SEED_TEMPLATE_DB: Optional[str] = None


def v2_only(fn):
    return unittest.skipUnless(
        STRICT_V2,
        "V2 contract check; set PADDY_E2E_STRICT_V2=1 for M4_FINAL gate",
    )(fn)


def setUpModule() -> None:
    global _MODULE_TMPDIR, _SEED_TEMPLATE_DB
    _MODULE_TMPDIR = tempfile.TemporaryDirectory(prefix="paddy_e2e_seed_")
    _SEED_TEMPLATE_DB = os.path.join(_MODULE_TMPDIR.name, "seed_template.db")
    rebuild_database(force=True, db_path=_SEED_TEMPLATE_DB)


def tearDownModule() -> None:
    global _MODULE_TMPDIR, _SEED_TEMPLATE_DB
    if _MODULE_TMPDIR is not None:
        _MODULE_TMPDIR.cleanup()
        _MODULE_TMPDIR = None
        _SEED_TEMPLATE_DB = None


class _FakeHTTPResponse:
    """Minimal context-managed response matching urllib.request.urlopen return contract."""

    def __init__(self, body: bytes, status: int = 200, headers: Optional[Dict[str, str]] = None) -> None:
        self._body = body
        self.status = status
        self.headers = headers or {"Content-Type": "application/json"}

    def read(self, amt: Optional[int] = None) -> bytes:
        if amt is None:
            return self._body
        return self._body[:amt]

    def getheader(self, name: str, default: Optional[str] = None) -> Optional[str]:
        return self.headers.get(name, default)

    def __enter__(self) -> "_FakeHTTPResponse":
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


def _healthy_urlopen_router(url_or_req: Any, *args: Any, **kwargs: Any) -> _FakeHTTPResponse:
    url = url_or_req.full_url if hasattr(url_or_req, "full_url") else str(url_or_req)
    ist_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date()
    d0 = ist_today.isoformat()
    d1 = (ist_today + dt.timedelta(days=1)).isoformat()
    d2 = (ist_today + dt.timedelta(days=2)).isoformat()
    d0_slash = ist_today.strftime("%d/%m/%Y")
    noon_utc_ts = int(dt.datetime(ist_today.year, ist_today.month, ist_today.day, 12, 0, tzinfo=dt.timezone.utc).timestamp())

    if "open-meteo.com" in url:
        payload = {
            "current": {"relative_humidity_2m": 61},
            "daily": {
                "time": [d0, d1, d2],
                "temperature_2m_max": [24.8, 25.1, 24.5],
                "temperature_2m_min": [11.6, 12.0, 11.4],
                "precipitation_sum": [12.0, 6.5, 0.0],
            },
        }
        return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))
    if "open.er-api.com" in url or "frankfurter" in url:
        payload = {
            "result": "success",
            "base": "USD",
            "date": d0,
            "time_last_update_unix": noon_utc_ts,
            "rates": {"INR": 84.50},
        }
        return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))
    if "data.gov.in" in url or "agmarknet" in url:
        payload = {
            "records": [
                {
                    "state": "Uttar Pradesh",
                    "district": "Aligarh",
                    "market": "Khair",
                    "commodity": "Paddy(Dhan)(Basmati)",
                    "variety": "1718",
                    "arrival_date": d0_slash,
                    "min_price": "4600",
                    "max_price": "4780",
                    "modal_price": "4710",
                }
            ]
        }
        return _FakeHTTPResponse(json.dumps(payload).encode("utf-8"))
    if "commodityonline.com" in url:
        html = (
            "<html><body><table>"
            "<tr><th>Market</th><th>Commodity</th><th>Variety</th><th>Date</th><th>Min</th><th>Max</th><th>Modal</th></tr>"
            f"<tr><td>Khair</td><td>Paddy(Dhan)(Basmati)</td><td>1718</td><td>{d0_slash}</td><td>4600</td><td>4780</td><td>4710</td></tr>"
            "</table></body></html>"
        )
        return _FakeHTTPResponse(html.encode("utf-8"), headers={"Content-Type": "text/html"})
    if "sntcgroup.com" in url:
        html = (
            "<html><body><table>"
            "<tr><td>1718 Golden Sella</td><td>₹ 9550 - 9750</td></tr>"
            "<tr><td>1121 Creamy Sella</td><td>₹ 9200 - 9420</td></tr>"
            "</table></body></html>"
        )
        return _FakeHTTPResponse(html.encode("utf-8"), headers={"Content-Type": "text/html"})
    raise urllib.error.URLError(f"Unexpected test URL: {url}")


def _failing_urlopen(url_or_req: Any, *args: Any, **kwargs: Any) -> Any:
    url = url_or_req.full_url if hasattr(url_or_req, "full_url") else str(url_or_req)
    raise urllib.error.HTTPError(url, 503, "Service Unavailable", hdrs={}, fp=None)


class _SocketPairServerShim:
    server_address = ("127.0.0.1", 0)
    server_name = "127.0.0.1"
    server_port = 0


class EphemeralServerHarness:
    """
    Context-managed isolated server + temp SQLite DB harness.
    Never mutates data/basmati_intelligence.db or data/seed_market_data.json.gz.
    """

    def __init__(self, copy_seed: bool = True) -> None:
        self.copy_seed = copy_seed
        self._tmpdir: Optional[tempfile.TemporaryDirectory] = None
        self.db_path: str = ""
        self._orig_db_mod_path: str = ""
        self._orig_srv_mod_path: str = ""
        self._httpd: Optional[ThreadingHTTPServer] = None
        self._thread: Optional[threading.Thread] = None
        self.port: int = 0
        self._use_socketpair: bool = False

    def __enter__(self) -> "EphemeralServerHarness":
        self._tmpdir = tempfile.TemporaryDirectory(prefix="paddy_e2e_srv_")
        self.db_path = os.path.join(self._tmpdir.name, "e2e_basmati.db")
        if self.copy_seed and _SEED_TEMPLATE_DB and os.path.exists(_SEED_TEMPLATE_DB):
            shutil.copy2(_SEED_TEMPLATE_DB, self.db_path)
        elif self.copy_seed:
            rebuild_database(force=True, db_path=self.db_path)

        self._orig_db_mod_path = db_mod.DB_PATH
        self._orig_srv_mod_path = srv_mod.DB_PATH
        db_mod.DB_PATH = self.db_path
        srv_mod.DB_PATH = self.db_path
        self.reset_server_caches()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), BasmatiRequestHandler)
        self.port = int(self._httpd.server_address[1])
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()

        # Probe real TCP loopback; fall back to socketpair ONLY if sandbox raises EPERM
        try:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5.0)
            conn.request("GET", "/api/health")
            resp = conn.getresponse()
            resp.read()
            conn.close()
            self._use_socketpair = False
        except PermissionError as exc:
            if exc.errno == errno.EPERM:
                self._use_socketpair = True
            else:
                raise
        return self

    def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> None:
        if self._httpd is not None:
            try:
                self._httpd.shutdown()
                self._httpd.server_close()
            except Exception:
                pass
        if self._thread is not None:
            self._thread.join(timeout=3.0)
        self.reset_server_caches()
        db_mod.DB_PATH = self._orig_db_mod_path
        srv_mod.DB_PATH = self._orig_srv_mod_path
        if self._tmpdir is not None:
            self._tmpdir.cleanup()

    @staticmethod
    def reset_server_caches() -> None:
        srv_mod._CACHED_BASE_SNAPSHOT = None
        srv_mod._CACHED_LIVE_FEEDS = None
        for attr in ("_CACHED_LIVE_SYNC_AT", "_LAST_LIVE_SYNC_AT", "_LAST_LIVE_SYNC_TS"):
            if hasattr(srv_mod, attr):
                setattr(srv_mod, attr, 0.0)

    def request(
        self,
        method: str,
        path: str,
        body: Optional[bytes] = None,
        headers: Optional[Dict[str, str]] = None,
        timeout: float = 25.0,
    ) -> Tuple[int, Dict[str, str], bytes]:
        hdrs = dict(headers or {})
        if not self._use_socketpair:
            conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
            try:
                conn.request(method, path, body=body, headers=hdrs)
                resp = conn.getresponse()
                raw = resp.read()
                resp_headers = {k.lower(): v for k, v in resp.getheaders()}
                return resp.status, resp_headers, raw
            finally:
                conn.close()

        # Sandbox fallback over socket.socketpair() exercising genuine BasmatiRequestHandler
        client_sock, server_sock = socket.socketpair()
        client_sock.settimeout(timeout)
        server_sock.settimeout(timeout)
        raw_req_lines = [f"{method} {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}", "Connection: close"]
        if body is not None and "Content-Length" not in hdrs and "content-length" not in hdrs:
            hdrs["Content-Length"] = str(len(body))
        for k, v in hdrs.items():
            raw_req_lines.append(f"{k}: {v}")
        req_bytes = ("\r\n".join(raw_req_lines) + "\r\n\r\n").encode("utf-8") + (body or b"")

        def _serve_one() -> None:
            try:
                BasmatiRequestHandler(server_sock, ("127.0.0.1", 0), _SocketPairServerShim())
            finally:
                try:
                    server_sock.close()
                except Exception:
                    pass

        t = threading.Thread(target=_serve_one, daemon=True)
        t.start()
        try:
            client_sock.sendall(req_bytes)
            resp = http.client.HTTPResponse(client_sock)
            resp.begin()
            raw = resp.read()
            resp_headers = {k.lower(): v for k, v in resp.getheaders()}
            return resp.status, resp_headers, raw
        finally:
            client_sock.close()
            t.join(timeout=timeout)

    def get_json(self, path: str) -> Tuple[int, Dict[str, str], Any]:
        status, hdrs, raw = self.request("GET", path)
        return status, hdrs, json.loads(raw.decode("utf-8"))

    def post_json(self, path: str, payload: Any) -> Tuple[int, Dict[str, str], Any]:
        body = json.dumps(payload).encode("utf-8")
        status, hdrs, raw = self.request(
            "POST", path, body=body, headers={"Content-Type": "application/json"}
        )
        return status, hdrs, json.loads(raw.decode("utf-8"))

    def delete_json(self, path: str) -> Tuple[int, Dict[str, str], Any]:
        status, hdrs, raw = self.request("DELETE", path)
        return status, hdrs, json.loads(raw.decode("utf-8"))


# ---------- Schema Normalization Helpers (V1 backward-compat + V2) ----------

def _get_cluster_id(snap: Dict[str, Any]) -> str:
    if isinstance(snap.get("cluster"), dict) and snap["cluster"].get("id"):
        return str(snap["cluster"]["id"])
    return str(snap.get("mill_cluster", ""))


def _get_arbitrage(vd: Dict[str, Any]) -> List[Dict[str, Any]]:
    if "mandi_arbitrage" in vd:
        return vd["mandi_arbitrage"]
    return vd.get("arbitrage", [])


def _arb_field(row: Dict[str, Any], *keys: str) -> Any:
    for k in keys:
        if k in row and row[k] is not None:
            return row[k]
    return None


def _get_horizons_map(forecast_obj: Dict[str, Any]) -> Dict[str, Dict[str, Any]]:
    if isinstance(forecast_obj.get("horizons"), dict):
        return forecast_obj["horizons"]
    out: Dict[str, Dict[str, Any]] = {}
    for item in forecast_obj.get("horizon_ladder", []):
        out[f"{item['horizon_days']}d"] = item
    return out


def _h_p10(h: Dict[str, Any]) -> float:
    return float(h.get("p10_bear", h.get("p10_inr")))


def _h_p50(h: Dict[str, Any]) -> float:
    return float(h.get("p50_base", h.get("point_inr")))


def _h_p90(h: Dict[str, Any]) -> float:
    return float(h.get("p90_bull", h.get("p90_inr")))


def _get_drivers(forecast_obj: Dict[str, Any]) -> List[Dict[str, Any]]:
    return forecast_obj.get("drivers_30d") or forecast_obj.get("drivers") or []


def _get_export_netback(vd: Dict[str, Any]) -> Dict[str, Any]:
    if isinstance(vd.get("export_netback"), dict):
        return vd["export_netback"]
    return (vd.get("crush") or {}).get("export_netback", {})


# =====================================================================
# Read-Only E2E Tests: Tier 1 (F1, F2, F4, F5), Tier 2, Tier 3, Tier 4
# =====================================================================

class E2EReadOnlyApiTests(unittest.TestCase):
    harness: EphemeralServerHarness
    base_snap: Dict[str, Any]

    @classmethod
    def setUpClass(cls) -> None:
        cls._urlopen_patcher = mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen)
        cls._urlopen_patcher.start()
        cls.harness = EphemeralServerHarness(copy_seed=True)
        cls.harness.__enter__()
        status, _, cls.base_snap = cls.harness.get_json("/api/intelligence?cluster=aligarh")
        if status != 200:
            raise RuntimeError(f"Expected 200 on initial intelligence load, got {status}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.harness.__exit__(None, None, None)
        cls._urlopen_patcher.stop()

    # ---------- TIER 1: Category-Partition (F1, F2, F4, F5) ----------

    def test_t1_01_health_endpoint(self) -> None:
        status, hdrs, data = self.harness.get_json("/api/health")
        self.assertEqual(status, 200)
        self.assertIn("application/json", hdrs.get("content-type", ""))
        self.assertEqual(hdrs.get("cache-control"), "no-store")
        self.assertTrue(data["ok"])
        self.assertTrue(bool(data.get("service")))

    def test_t1_02_root_and_index_html(self) -> None:
        for path in ("/", "/index.html"):
            status, hdrs, raw = self.harness.request("GET", path)
            self.assertEqual(status, 200)
            self.assertIn("text/html", hdrs.get("content-type", ""))
            html = raw.decode("utf-8")
            self.assertIn("DhanyaQuant", html)
            self.assertIn("/app.js", html)

    def test_t1_03_static_js_and_css_mime_types(self) -> None:
        st_js, hdr_js, raw_js = self.harness.request("GET", "/app.js")
        self.assertEqual(st_js, 200)
        self.assertIn("javascript", hdr_js.get("content-type", ""))
        self.assertGreater(len(raw_js), 1000)

        st_css, hdr_css, raw_css = self.harness.request("GET", "/styles.css")
        self.assertEqual(st_css, 200)
        self.assertIn("text/css", hdr_css.get("content-type", ""))
        self.assertGreater(len(raw_css), 1000)

    def test_t1_04_path_traversal_neutralization(self) -> None:
        for evil_path in ("/../backend/server.py", "/../../etc/passwd", "/%2e%2e/backend/database.py"):
            status, _, raw = self.harness.request("GET", evil_path)
            body = raw.decode("utf-8", errors="replace")
            self.assertIn(status, (200, 400, 403, 404))
            self.assertNotIn("ThreadingHTTPServer", body)
            self.assertNotIn("root:x:0:0", body)

    def test_t1_05_unknown_api_routes(self) -> None:
        st_post, _, d_post = self.harness.post_json("/api/does-not-exist", {"x": 1})
        self.assertEqual(st_post, 404)
        self.assertIn("error", d_post)

        st_del, _, d_del = self.harness.delete_json("/api/does-not-exist")
        self.assertEqual(st_del, 404)
        self.assertIn("error", d_del)

    def test_t1_06_malformed_json_post(self) -> None:
        status, _, raw = self.harness.request(
            "POST",
            "/api/crush-simulate",
            body=b"{bad",
            headers={"Content-Type": "application/json"},
        )
        self.assertEqual(status, 400)
        payload = json.loads(raw.decode("utf-8"))
        self.assertIn("Invalid JSON", payload["error"])

    def test_t1_07_intelligence_default_cluster_aligarh(self) -> None:
        status, _, snap = self.harness.get_json("/api/intelligence")
        self.assertEqual(status, 200)
        self.assertEqual(_get_cluster_id(snap), "aligarh")
        self.assertEqual(set(snap["varieties"].keys()), {"1718", "1121", "1509"})
        self.assertTrue(bool(snap.get("latest_market_date") or snap.get("as_of_market_date")))

    def test_t1_08_intelligence_all_four_clusters_freight_differs(self) -> None:
        clusters = ("aligarh", "bulandshahr", "mathura", "bareilly")
        aligarh_distances: Dict[str, float] = {}
        for cl in clusters:
            status, _, snap = self.harness.get_json(f"/api/intelligence?cluster={cl}")
            self.assertEqual(status, 200)
            self.assertEqual(_get_cluster_id(snap), cl)
            arb = _get_arbitrage(snap["varieties"]["1718"])
            self.assertGreater(len(arb), 10)
            aligarh_row = next(r for r in arb if "Aligarh" in str(_arb_field(r, "mandi_name", "mandi")))
            aligarh_distances[cl] = float(_arb_field(aligarh_row, "distance_km", "dist_km"))
        self.assertLess(aligarh_distances["aligarh"], aligarh_distances["bareilly"])
        self.assertGreater(len(set(aligarh_distances.values())), 2)

    def test_t1_09_unknown_cluster_fallback(self) -> None:
        status, _, snap = self.harness.get_json("/api/intelligence?cluster=mars")
        self.assertEqual(status, 200)
        self.assertEqual(_get_cluster_id(snap), "aligarh")

    def test_t1_10_arbitrage_up_ordering_and_signals(self) -> None:
        valid_signals = {"STRONG BUY POCKET", "FAIR PARITY", "EXPENSIVE LANDED"}
        for var in ("1718", "1121", "1509"):
            arb = _get_arbitrage(self.base_snap["varieties"][var])
            self.assertGreater(len(arb), 5)
            seen_bellwether = False
            for row in arb:
                is_up = bool(row.get("is_western_up", str(row.get("state", "")) == "UP"))
                if not is_up:
                    seen_bellwether = True
                elif seen_bellwether:
                    self.fail(f"Western UP mandi appeared after bellwether in {var}: {row}")
                self.assertIn(row["arb_signal"], valid_signals)

    def test_t1_11_etah_present_in_v1_and_mainpuri_saharanpur_in_v2(self) -> None:
        arb_1718 = _get_arbitrage(self.base_snap["varieties"]["1718"])
        names = [str(_arb_field(r, "mandi_name", "mandi")) for r in arb_1718]
        self.assertTrue(any("Etah" in n for n in names), f"Etah missing from {names}")
        if STRICT_V2:
            # Verify Mainpuri & Saharanpur via strictly opaque-box HTTP ingest + GET /api/intelligence
            latest_d = dt.date.fromisoformat(
                self.base_snap.get("latest_market_date") or self.base_snap["as_of_market_date"]
            )
            d_str = (latest_d + dt.timedelta(days=1)).strftime("%d/%m/%y")
            sms = (
                f"{d_str}, 14:30 - Broker A: *MAINPURI MANDI-UP*\n"
                "1718 PADDY COMBINED 4430-4570+(20)\n\n"
                f"{d_str}, 14:35 - Broker B: *SAHARANPUR MANDI-UP*\n"
                "1718 PADDY COMBINED 4490-4620+(15)\n"
            )
            with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
                with EphemeralServerHarness(copy_seed=True) as h:
                    st_post, _, res = h.post_json("/api/ingest-whatsapp", {"text": sms, "cluster": "aligarh"})
                    self.assertEqual(st_post, 200)
                    self.assertEqual(res["ingestion"]["paddy_extracted"], 2)
                    st_get, _, snap_after = h.get_json("/api/intelligence?cluster=aligarh&refresh=0")
                    self.assertEqual(st_get, 200)
                    arb_after = _get_arbitrage(snap_after["varieties"]["1718"])
                    names_after = [str(_arb_field(r, "mandi_name", "mandi")) for r in arb_after]
                    self.assertTrue(any("Mainpuri" in n for n in names_after), f"Mainpuri missing from {names_after}")
                    self.assertTrue(any("Saharanpur" in n for n in names_after), f"Saharanpur missing from {names_after}")

    @v2_only
    def test_t1_12_moisture_katoti_and_bardana_params(self) -> None:
        st0, _, s0 = self.harness.get_json("/api/intelligence?cluster=aligarh&moisture=14.0&bardana=0")
        st1, _, s1 = self.harness.get_json("/api/intelligence?cluster=aligarh&moisture=16.5&bardana=60")
        self.assertEqual(st0, 200)
        self.assertEqual(st1, 200)
        row0 = _get_arbitrage(s0["varieties"]["1718"])[0]
        row1 = _get_arbitrage(s1["varieties"]["1718"])[0]
        self.assertIn("moisture_katoti_inr", row1)
        self.assertIn("bardana_inr", row1)
        self.assertGreater(float(row1["moisture_katoti_inr"]), float(row0.get("moisture_katoti_inr", 0.0)))
        self.assertGreater(float(row1["bardana_inr"]), float(row0.get("bardana_inr", 0.0)))
        self.assertGreater(
            float(_arb_field(row1, "landed_inr", "landed_mill_gate_qtl")),
            float(_arb_field(row0, "landed_inr", "landed_mill_gate_qtl")),
        )

    def test_t1_17_all_nine_forecast_series_invariants(self) -> None:
        for var in ("1718", "1121", "1509"):
            forecasts = self.base_snap["varieties"][var]["forecasts"]
            self.assertEqual(
                set(forecasts.keys()),
                {"paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"},
            )
            for ak, fobj in forecasts.items():
                hmap = _get_horizons_map(fobj)
                for hk in ("7d", "14d", "30d", "60d", "90d"):
                    self.assertIn(hk, hmap, f"Missing {hk} in {var}/{ak}")
                    p10 = _h_p10(hmap[hk])
                    p50 = _h_p50(hmap[hk])
                    p90 = _h_p90(hmap[hk])
                    self.assertLess(p10, p50, f"Expected p10 < p50 in {var}/{ak}/{hk}")
                    self.assertLess(p50, p90, f"Expected p50 < p90 in {var}/{ak}/{hk}")
                self.assertEqual(len(fobj["daily_forecast_curve"]), 90)

    def test_t1_18_causal_drivers_30d_sum_consistency(self) -> None:
        fobj = self.base_snap["varieties"]["1718"]["forecasts"]["paddy_combine_up"]
        drivers = _get_drivers(fobj)
        self.assertGreater(len(drivers), 0)
        h30 = _get_horizons_map(fobj)["30d"]
        spot = float(fobj["spot_price"])
        delta_30 = float(h30.get("delta_inr", _h_p50(h30) - spot))
        driver_sum = sum(float(d["impact_inr"]) for d in drivers)
        self.assertAlmostEqual(driver_sum, delta_30, delta=2.0)

    @v2_only
    def test_t1_19_honest_walk_forward_backtest_fields(self) -> None:
        coverages: List[float] = []
        for var in ("1718", "1121", "1509"):
            for ak, fobj in self.base_snap["varieties"][var]["forecasts"].items():
                bt = fobj["backtest"]
                # Support either per-horizon dict or unified V2 backtest dict
                if "14d" in bt and isinstance(bt["14d"], dict):
                    b_primary = bt["14d"]
                else:
                    b_primary = bt
                self.assertIn("skill_vs_naive_pct", b_primary)
                self.assertIn("empirical_coverage_pct", b_primary)
                self.assertIn("n_eval_real", b_primary)
                self.assertIn("confidence_tier", b_primary)
                self.assertIn(b_primary["confidence_tier"], ("Low", "Moderate", "High"))
                self.assertGreater(int(b_primary["n_eval_real"]), 0, f"Expected real OOS eval count > 0 in {var}/{ak}")
                cov = float(b_primary["empirical_coverage_pct"])
                self.assertGreaterEqual(cov, 0.0)
                self.assertLessEqual(cov, 100.0)
                coverages.append(cov)
        self.assertEqual(len(coverages), 9)
        self.assertTrue(
            len(set(coverages)) > 1 or coverages[0] != 83.3,
            f"All 9 series share hardcoded V1 constant coverage 83.3%: {coverages}",
        )

    def test_t1_20_crush_golden_sella_optimal(self) -> None:
        st, _, res = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4600, "sella_price": 8850, "golden_price": 9600},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res["optimal_boiler_line"], "Golden Sella")
        self.assertGreater(res["boiler_advantage_inr_qtl"], 0)

    def test_t1_21_crush_creamy_sella_optimal_when_spread_collapses(self) -> None:
        st, _, res = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4600, "sella_price": 9200, "golden_price": 9000},
        )
        self.assertEqual(st, 200)
        self.assertEqual(res["optimal_boiler_line"], "White / Creamy Sella")

    def test_t1_22_crush_byproduct_and_processing_overrides(self) -> None:
        base_payload = {"variety": "1718", "paddy_price": 4500, "sella_price": 8850, "golden_price": 9550}
        _, _, base_res = self.harness.post_json("/api/crush-simulate", base_payload)
        ov_payload = {
            **base_payload,
            "overrides": {"bran_rate_kg": 30.0, "husk_rate_kg": 8.0, "sella_proc_cost": 120.0},
        }
        st, _, ov_res = self.harness.post_json("/api/crush-simulate", ov_payload)
        self.assertEqual(st, 200)
        self.assertGreater(
            ov_res["sella"]["byproduct_bran_husk_rev"],
            base_res["sella"]["byproduct_bran_husk_rev"],
        )
        self.assertLess(
            ov_res["sella"]["processing_plus_pack_qtl"],
            base_res["sella"]["processing_plus_pack_qtl"],
        )

    @v2_only
    def test_t1_23_reverse_mundra_fob_max_safe_paddy_bid(self) -> None:
        st1, _, r1 = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4500, "target_fob_usd_mt": 1020, "port_freight_inr": 520},
        )
        st2, _, r2 = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4500, "target_fob_usd_mt": 1120, "port_freight_inr": 520},
        )
        st3, _, r3 = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4500, "target_fob_usd_mt": 1020, "port_freight_inr": 720},
        )
        self.assertEqual((st1, st2, st3), (200, 200, 200))
        bid1 = float(r1.get("max_safe_paddy_bid_inr") or r1.get("export_netback", {}).get("max_safe_paddy_bid_inr"))
        bid2 = float(r2.get("max_safe_paddy_bid_inr") or r2.get("export_netback", {}).get("max_safe_paddy_bid_inr"))
        bid3 = float(r3.get("max_safe_paddy_bid_inr") or r3.get("export_netback", {}).get("max_safe_paddy_bid_inr"))
        self.assertGreater(bid2, bid1)
        self.assertLess(bid3, bid1)

    # ---------- TIER 2: Boundary Value Analysis (Read-Only BVA) ----------

    def test_t2_01_crush_paddy_price_boundaries(self) -> None:
        for p in (0, 1, 2000, 4500, 9000):
            st, _, res = self.harness.post_json(
                "/api/crush-simulate",
                {"variety": "1718", "paddy_price": p, "sella_price": 8850, "golden_price": 9550},
            )
            self.assertEqual(st, 200)
            self.assertIn("net_margin_per_qtl_paddy", res["golden_sella"])
        _, _, r_low = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 2000})
        _, _, r_high = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 9000})
        self.assertGreater(r_low["golden_sella"]["net_margin_per_qtl_paddy"], 0)
        self.assertLess(r_high["golden_sella"]["net_margin_per_qtl_paddy"], 0)

    def test_t2_02_crush_moisture_boundaries(self) -> None:
        _, _, r12 = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 4500, "overrides": {"moisture_pct": 12.0}})
        _, _, r14 = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 4500, "overrides": {"moisture_pct": 14.0}})
        _, _, r141 = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 4500, "overrides": {"moisture_pct": 14.1}})
        _, _, r24 = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 4500, "overrides": {"moisture_pct": 24.0}})
        self.assertEqual(r12["sella"]["head_rice_yield_kg"], r14["sella"]["head_rice_yield_kg"])
        self.assertLess(r141["sella"]["head_rice_yield_kg"], r14["sella"]["head_rice_yield_kg"])
        # Clamp yield_scale >= 0.88 => 45.5 * 0.88 = 40.04
        self.assertGreaterEqual(r24["sella"]["head_rice_yield_kg"], 40.0)

    def test_t2_03_crush_sella_head_pct_zero_and_range(self) -> None:
        st0, _, r0 = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 4500, "overrides": {"sella_head_pct": 0.0}})
        st30, _, r30 = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 4500, "overrides": {"sella_head_pct": 30.0}})
        st62, _, r62 = self.harness.post_json("/api/crush-simulate", {"variety": "1718", "paddy_price": 4500, "overrides": {"sella_head_pct": 62.0}})
        self.assertEqual((st0, st30, st62), (200, 200, 200))
        self.assertGreater(r62["sella"]["head_rice_rev"], r30["sella"]["head_rice_rev"])
        self.assertGreater(r0["sella"]["breakeven_rice_price_qtl"], 0)

    def test_t2_04_crush_hold_months_and_cc_interest_boundaries(self) -> None:
        _, _, r0 = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4500, "overrides": {"hold_months": 0.0, "cc_interest_pa": 0.0}},
        )
        _, _, r12 = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4500, "overrides": {"hold_months": 12.0, "cc_interest_pa": 20.0}},
        )
        self.assertEqual(r0["sella"]["working_capital_carry_qtl"], 0.0)
        landed = r12["sella"]["landed_paddy_cost_qtl"]
        self.assertAlmostEqual(r12["sella"]["working_capital_carry_qtl"], round(landed * 0.20 + 144.0, 1), delta=0.2)

    def test_t2_05_crush_mandi_tax_and_arthiya_boundaries(self) -> None:
        _, _, r0 = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4500, "overrides": {"mandi_tax_pct": 0.0, "arthiya_pct": 0.0, "freight_qtl": 42.0}},
        )
        _, _, rmax = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4500, "overrides": {"mandi_tax_pct": 6.0, "arthiya_pct": 5.0, "freight_qtl": 42.0}},
        )
        self.assertEqual(r0["sella"]["landed_paddy_cost_qtl"], 4542.0)
        self.assertEqual(rmax["sella"]["landed_paddy_cost_qtl"], round(4500.0 * 1.11 + 42.0, 1))

    def test_t2_06_crush_empty_json_defaults(self) -> None:
        st, _, res = self.harness.post_json("/api/crush-simulate", {})
        self.assertEqual(st, 200)
        self.assertEqual(res["variety"], "1718")
        self.assertEqual(res["paddy_input_qtl"], 4500.0)

    @v2_only
    def test_t2_07_crush_non_numeric_returns_400(self) -> None:
        st, _, res = self.harness.post_json("/api/crush-simulate", {"paddy_price": "abc"})
        self.assertEqual(st, 400)
        self.assertIn("error", res)

    def test_t2_19_arb_signal_threshold_invariants(self) -> None:
        for var in ("1718", "1121", "1509"):
            for row in _get_arbitrage(self.base_snap["varieties"][var]):
                diff = float(_arb_field(row, "vs_up_avg_inr", "landed_vs_local_diff"))
                sig = row["arb_signal"]
                if diff <= -60.0:
                    self.assertEqual(sig, "STRONG BUY POCKET")
                elif diff <= 15.0:
                    self.assertEqual(sig, "FAIR PARITY")
                else:
                    self.assertEqual(sig, "EXPENSIVE LANDED")

    def test_t2_21_forecast_horizon_grid_and_90d_curve_alignment(self) -> None:
        latest_date = dt.date.fromisoformat(
            self.base_snap.get("latest_market_date") or self.base_snap["as_of_market_date"]
        )
        fobj = self.base_snap["varieties"]["1718"]["forecasts"]["paddy_combine_up"]
        curve = fobj["daily_forecast_curve"]
        self.assertEqual(len(curve), 90)
        self.assertEqual(curve[0]["day"], 1)
        self.assertEqual(curve[0]["date"], (latest_date + dt.timedelta(days=1)).isoformat())
        self.assertEqual(curve[-1]["day"], 90)
        self.assertEqual(curve[-1]["date"], (latest_date + dt.timedelta(days=90)).isoformat())
        for pt in curve:
            self.assertLessEqual(pt["p10"], pt["p50"])
            self.assertLessEqual(pt["p50"], pt["p90"])

    def test_t2_22_conformal_q_radius_floor_45(self) -> None:
        for var in ("1718", "1121", "1509"):
            for ak, fobj in self.base_snap["varieties"][var]["forecasts"].items():
                for hk, h in _get_horizons_map(fobj).items():
                    half_w = _h_p90(h) - _h_p50(h)
                    self.assertGreaterEqual(half_w, 44.9, f"{var}/{ak}/{hk} half-width {half_w} < 45")

    def test_t2_23_ramadan_countdown_in_snapshot(self) -> None:
        days = self.base_snap["dataset_summary"]["days_to_ramadan_2027"]
        self.assertIsInstance(days, int)
        self.assertGreaterEqual(days, 0)
        self.assertLessEqual(days, 380)

    # ---------- TIER 3: Pairwise Combinatorial Covering Array (24 Cases) ----------

    def test_t3_pairwise_combinatorial_api_matrix(self) -> None:
        # 2-way covering array over Cluster x Variety x Asset x Crush Horizon x Range x Feed Mode
        pairwise_cases = [
            ("T3-01", "aligarh", "1718", "paddy_combine_up", "spot"),
            ("T3-02", "aligarh", "1121", "rice_sella_up", "30d"),
            ("T3-03", "aligarh", "1509", "rice_golden_sella_up", "60d"),
            ("T3-04", "bulandshahr", "1718", "rice_sella_up", "60d"),
            ("T3-05", "bulandshahr", "1121", "rice_golden_sella_up", "spot"),
            ("T3-06", "bulandshahr", "1509", "paddy_combine_up", "30d"),
            ("T3-07", "mathura", "1718", "rice_golden_sella_up", "30d"),
            ("T3-08", "mathura", "1121", "paddy_combine_up", "60d"),
            ("T3-09", "mathura", "1509", "rice_sella_up", "spot"),
            ("T3-10", "bareilly", "1718", "rice_sella_up", "30d"),
            ("T3-11", "bareilly", "1121", "rice_golden_sella_up", "60d"),
            ("T3-12", "bareilly", "1509", "paddy_combine_up", "spot"),
            ("T3-13", "aligarh", "1718", "rice_golden_sella_up", "spot"),
            ("T3-14", "bulandshahr", "1509", "rice_sella_up", "30d"),
            ("T3-15", "mathura", "1121", "rice_golden_sella_up", "60d"),
            ("T3-16", "bareilly", "1718", "paddy_combine_up", "30d"),
            ("T3-17", "aligarh", "1121", "paddy_combine_up", "spot"),
            ("T3-18", "bulandshahr", "1718", "rice_sella_up", "spot"),
            ("T3-19", "mathura", "1509", "paddy_combine_up", "30d"),
            ("T3-20", "bareilly", "1121", "rice_sella_up", "60d"),
            ("T3-21", "aligarh", "1509", "rice_golden_sella_up", "spot"),
            ("T3-22", "bulandshahr", "1121", "paddy_combine_up", "30d"),
            ("T3-23", "mathura", "1718", "paddy_combine_up", "60d"),
            ("T3-24", "bareilly", "1509", "rice_golden_sella_up", "30d"),
        ]
        cluster_cache: Dict[str, Dict[str, Any]] = {}
        for case_id, cluster, var, asset, horizon in pairwise_cases:
            with self.subTest(case_id=case_id):
                if cluster not in cluster_cache:
                    st, _, snap = self.harness.get_json(f"/api/intelligence?cluster={cluster}")
                    self.assertEqual(st, 200)
                    cluster_cache[cluster] = snap
                snap = cluster_cache[cluster]
                self.assertEqual(_get_cluster_id(snap), cluster)
                vd = snap["varieties"][var]
                fobj = vd["forecasts"][asset]
                self.assertGreater(float(fobj["spot_price"]), 1500.0)
                hmap = _get_horizons_map(fobj)
                self.assertLess(_h_p10(hmap["30d"]), _h_p90(hmap["30d"]))

                paddy_p = float(vd["forecasts"]["paddy_combine_up"]["spot_price"])
                if horizon == "spot":
                    sella_p = float(vd["forecasts"]["rice_sella_up"]["spot_price"])
                    golden_p = float(vd["forecasts"]["rice_golden_sella_up"]["spot_price"])
                    hold_m = 0.25
                else:
                    sella_p = _h_p50(_get_horizons_map(vd["forecasts"]["rice_sella_up"])[horizon])
                    golden_p = _h_p50(_get_horizons_map(vd["forecasts"]["rice_golden_sella_up"])[horizon])
                    hold_m = 1.0 if horizon == "30d" else 2.0

                st_c, _, cr = self.harness.post_json(
                    "/api/crush-simulate",
                    {
                        "variety": var,
                        "paddy_price": paddy_p,
                        "sella_price": sella_p,
                        "golden_price": golden_p,
                        "overrides": {"hold_months": hold_m},
                    },
                )
                self.assertEqual(st_c, 200)
                self.assertIn(cr["optimal_boiler_line"], ("Golden Sella", "White / Creamy Sella"))

    # ---------- TIER 4: Read-Only Real-World Procurement Workflows ----------

    def test_t4_03_aligarh_vs_bareilly_cluster_procurement_switch(self) -> None:
        _, _, aligarh_snap = self.harness.get_json("/api/intelligence?cluster=aligarh")
        _, _, bareilly_snap = self.harness.get_json("/api/intelligence?cluster=bareilly")
        a_up = [r for r in _get_arbitrage(aligarh_snap["varieties"]["1718"]) if r.get("is_western_up", True)]
        b_up = [r for r in _get_arbitrage(bareilly_snap["varieties"]["1718"]) if r.get("is_western_up", True)]
        a_map = {_arb_field(r, "mandi_name", "mandi"): r for r in a_up}
        b_map = {_arb_field(r, "mandi_name", "mandi"): r for r in b_up}
        self.assertLess(
            float(_arb_field(a_map["Aligarh Mandi"], "distance_km", "dist_km")),
            float(_arb_field(b_map["Aligarh Mandi"], "distance_km", "dist_km")),
        )
        self.assertLess(
            float(_arb_field(a_map["Aligarh Mandi"], "landed_mill_gate_qtl", "landed_inr")),
            float(_arb_field(b_map["Aligarh Mandi"], "landed_mill_gate_qtl", "landed_inr")),
        )
        self.assertLess(
            float(_arb_field(b_map["Chhibramau Mandi"], "distance_km", "dist_km")),
            float(_arb_field(a_map["Chhibramau Mandi"], "distance_km", "dist_km")),
        )

    def test_t4_05_hath_to_combine_parity_comparison(self) -> None:
        arb = _get_arbitrage(self.base_snap["varieties"]["1718"])
        hath_rows = [r for r in arb if "Hath" in str(r.get("price_basis", ""))]
        combine_rows = [
            r for r in arb
            if "Combine" in str(r.get("price_basis", "")) and "Hath" not in str(r.get("price_basis", ""))
        ]
        self.assertGreaterEqual(len(hath_rows), 1, "Expected at least one Hath -> Combine parity row in 1718 arbitrage")
        self.assertGreaterEqual(len(combine_rows), 1, "Expected at least one Direct Combine Boli row in 1718 arbitrage")

        # Opaque-box verification of exact -310 INR/qtl Hath -> Combine spread adjustment for 1718
        latest_d = dt.date.fromisoformat(
            self.base_snap.get("latest_market_date") or self.base_snap["as_of_market_date"]
        )
        next_d_str = (latest_d + dt.timedelta(days=1)).strftime("%d/%m/%y")
        sms = (
            f"{next_d_str}, 11:00 am - B: *ETAH MANDI-UP*\n"
            "1718 PADDY HATH 4800-4800\n\n"
            f"{next_d_str}, 11:05 am - B: *SAMBHAL MANDI-UP*\n"
            "1718 PADDY COMBINED 4800-4800\n"
        )
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                st, _, res = h.post_json("/api/ingest-whatsapp", {"text": sms, "cluster": "aligarh"})
                self.assertEqual(st, 200)
                self.assertEqual(res["ingestion"]["paddy_extracted"], 2)
                arb_after = _get_arbitrage(res["snapshot"]["varieties"]["1718"])
                etah_row = next(r for r in arb_after if "Etah" in str(_arb_field(r, "mandi_name", "mandi")))
                sambhal_row = next(r for r in arb_after if "Sambhal" in str(_arb_field(r, "mandi_name", "mandi")))
                self.assertIn("Hath", str(etah_row.get("price_basis", "")))
                self.assertIn("Direct Combine", str(sambhal_row.get("price_basis", "")))
                etah_modal = float(_arb_field(etah_row, "combine_modal_qtl", "modal_inr"))
                sambhal_modal = float(_arb_field(sambhal_row, "combine_modal_qtl", "modal_inr"))
                self.assertAlmostEqual(sambhal_modal - etah_modal, 310.0, delta=0.5)
                self.assertAlmostEqual(etah_modal, 4490.0, delta=0.5)

    def test_t4_06_boiler_line_switch_spot_30d_60d_and_paddy_sensitivity(self) -> None:
        vd = self.base_snap["varieties"]["1718"]
        p_spot = float(vd["forecasts"]["paddy_combine_up"]["spot_price"])
        for h_key, hold_m in (("spot", 0.25), ("30d", 1.0), ("60d", 2.0)):
            if h_key == "spot":
                sp = float(vd["forecasts"]["rice_sella_up"]["spot_price"])
                gp = float(vd["forecasts"]["rice_golden_sella_up"]["spot_price"])
            else:
                sp = _h_p50(_get_horizons_map(vd["forecasts"]["rice_sella_up"])[h_key])
                gp = _h_p50(_get_horizons_map(vd["forecasts"]["rice_golden_sella_up"])[h_key])
            st, _, cr = self.harness.post_json(
                "/api/crush-simulate",
                {"variety": "1718", "paddy_price": p_spot, "sella_price": sp, "golden_price": gp, "overrides": {"hold_months": hold_m}},
            )
            self.assertEqual(st, 200)
            self.assertIn("profit_per_1000_qtl_lakh", cr["golden_sella"])

    @v2_only
    def test_t4_07_reverse_mundra_fob_export_bid_ceiling(self) -> None:
        st, _, res = self.harness.post_json(
            "/api/crush-simulate",
            {"variety": "1718", "paddy_price": 4600, "target_fob_usd_mt": 1020, "port_freight_inr": 520},
        )
        self.assertEqual(st, 200)
        max_bid = float(res.get("max_safe_paddy_bid_inr") or res.get("export_netback", {}).get("max_safe_paddy_bid_inr"))
        self.assertGreater(max_bid, 3000.0)
        self.assertLess(max_bid, 7000.0)

    @v2_only
    def test_t4_08_bran_husk_surge_and_sortex_rejection_stress(self) -> None:
        base_req = {"variety": "1718", "paddy_price": 4500, "sella_price": 8850, "golden_price": 9550}
        _, _, r_base = self.harness.post_json("/api/crush-simulate", base_req)
        _, _, r_stress = self.harness.post_json(
            "/api/crush-simulate",
            {
                **base_req,
                "overrides": {"bran_rate_kg": 28.0, "husk_rate_kg": 6.5, "rejection_pct": 4.0},
            },
        )
        self.assertGreater(r_stress["sella"]["byproduct_bran_husk_rev"], r_base["sella"]["byproduct_bran_husk_rev"])

    @v2_only
    def test_t4_16_scientific_honesty_audit_on_negative_skill(self) -> None:
        vd = self.base_snap["varieties"]["1718"]
        for ak in ("paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"):
            bt = vd["forecasts"][ak]["backtest"]
            b = bt["14d"] if "14d" in bt and isinstance(bt["14d"], dict) else bt
            self.assertIn("n_eval_real", b)
            self.assertIn("empirical_coverage_pct", b)
            self.assertIn("confidence_tier", b)
            if float(b["skill_vs_naive_pct"]) < 0:
                self.assertEqual(b["confidence_tier"], "Low")


# =====================================================================
# Live Sync & Fallback Resilience Tests (F3)
# =====================================================================

class E2ELiveSyncTests(unittest.TestCase):
    def test_t1_13_and_t4_12_live_sync_healthy_network(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_healthy_urlopen_router):
            with EphemeralServerHarness(copy_seed=True) as h:
                st, _, res = h.post_json("/api/sync-live", {"cluster": "aligarh", "force": True})
                self.assertEqual(st, 200)
                lf = res["live_feeds"]
                self.assertTrue(bool(lf.get("synced_at")))
                # Verify live FX 84.50 and rain alert 18.5 mm applied
                if "fx" in lf:
                    self.assertAlmostEqual(float(lf["fx"]["usd_inr"]), 84.50, places=2)
                    self.assertAlmostEqual(float(lf["weather"]["rain_next_7d_mm"]), 18.5, places=1)
                if "sources" in lf:
                    self.assertAlmostEqual(float(lf["usd_inr"]), 84.50, places=2)
                    self.assertIn("live", str(lf["sources"]["fx"]["status"]).lower())

    def test_t1_14_and_t4_13_and_t2_24_live_sync_outage_graceful_fallback(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                st, _, res = h.post_json("/api/sync-live", {"cluster": "aligarh"})
                self.assertEqual(st, 200)
                self.assertIn("live_feeds", res)
                self.assertIn("snapshot", res)
                self.assertTrue(bool(res["live_feeds"].get("synced_at")))

    @v2_only
    def test_t1_15_sync_live_persists_to_sqlite_and_updates_intelligence(self) -> None:
        ist_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date().isoformat()
        with mock.patch.dict(os.environ, {"DATA_GOV_API_KEY": "e2e-test-key"}):
            with mock.patch("urllib.request.urlopen", side_effect=_healthy_urlopen_router):
                with EphemeralServerHarness(copy_seed=True) as h:
                    st, _, sync_res = h.post_json("/api/sync-live", {"cluster": "aligarh"})
                    self.assertEqual(st, 200)
                    persistence = sync_res["persistence"]
                    self.assertGreaterEqual(int(persistence["new_paddy_quotes"]), 1)
                    self.assertGreaterEqual(int(persistence["new_rice_quotes"]), 1)
                    self.assertTrue(persistence["data_changed"])
                    self.assertTrue(sync_res["retrained"])

                    st2, _, snap2 = h.get_json("/api/intelligence?cluster=aligarh&refresh=0")
                    self.assertEqual(st2, 200)
                    lf = snap2["live_feeds"]
                    self.assertIn("sources", lf)
                    self.assertEqual(lf["sources"]["mandi_public"]["status"], "live")
                    self.assertEqual(lf["sources"]["sntc"]["status"], "live")
                    self.assertAlmostEqual(float(lf["usd_inr"]), 84.50, places=2)
                    self.assertAlmostEqual(float(_get_export_netback(snap2["varieties"]["1718"])["usd_inr"]), 84.50, places=2)

                    # Verify mocked Khair 4710 (Hath -> 4400.0 combine parity) persisted to SQLite & updated arbitrage
                    arb_1718 = _get_arbitrage(snap2["varieties"]["1718"])
                    khair = next(
                        r for r in arb_1718
                        if r.get("mandi_code") == "KHAIR" or "Khair" in str(_arb_field(r, "mandi_name", "mandi"))
                    )
                    self.assertEqual(khair["quote_date"], ist_today)
                    self.assertAlmostEqual(float(_arb_field(khair, "combine_modal_qtl", "modal_inr")), 4400.0, delta=0.5)

                    # Verify mocked SNTC 1718 Golden Sella (9550-9750 => mid 9650.0) persisted to SQLite deals & benchmarks
                    self.assertAlmostEqual(float(lf["sntc_benchmarks"]["1718"]["GOLDEN_SELLA"]), 9650.0, places=1)
                    sntc_deals = [
                        d for d in snap2["recent_deals"]
                        if d.get("variety") == "1718"
                        and d.get("grade") == "GOLDEN_SELLA"
                        and d.get("quote_date") == ist_today
                        and abs(float(d.get("mid_price", 0.0)) - 9650.0) < 0.5
                    ]
                    self.assertGreaterEqual(len(sntc_deals), 1, f"SNTC 9650 deal missing from recent_deals: {snap2['recent_deals'][:5]}")

    def test_t1_15b_sync_live_commodityonline_no_key_fallback(self) -> None:
        ist_today = dt.datetime.now(dt.timezone(dt.timedelta(hours=5, minutes=30))).date().isoformat()
        with mock.patch.dict(os.environ, {"DATA_GOV_API_KEY": ""}):
            with mock.patch("urllib.request.urlopen", side_effect=_healthy_urlopen_router):
                with EphemeralServerHarness(copy_seed=True) as h:
                    st, _, sync_res = h.post_json("/api/sync-live", {"cluster": "aligarh"})
                    self.assertEqual(st, 200)
                    lf = sync_res["live_feeds"]
                    self.assertEqual(lf["sources"]["mandi_public"]["status"], "live")
                    self.assertIn("CommodityOnline", lf["sources"]["mandi_public"]["detail"])
                    self.assertGreaterEqual(int(sync_res["persistence"]["new_paddy_quotes"]), 1)

                    st2, _, snap2 = h.get_json("/api/intelligence?cluster=aligarh&refresh=0")
                    self.assertEqual(st2, 200)
                    arb_1718 = _get_arbitrage(snap2["varieties"]["1718"])
                    khair = next(
                        r for r in arb_1718
                        if r.get("mandi_code") == "KHAIR" or "Khair" in str(_arb_field(r, "mandi_name", "mandi"))
                    )
                    self.assertEqual(khair["quote_date"], ist_today)
                    self.assertAlmostEqual(float(_arb_field(khair, "combine_modal_qtl", "modal_inr")), 4400.0, delta=0.5)

    @v2_only
    def test_t1_16_intelligence_refresh_1_vs_0(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_healthy_urlopen_router):
            with EphemeralServerHarness(copy_seed=True) as h:
                st1, _, s1 = h.get_json("/api/intelligence?cluster=aligarh&refresh=1")
                st0, _, s0 = h.get_json("/api/intelligence?cluster=aligarh&refresh=0")
                self.assertEqual((st1, st0), (200, 200))
                self.assertIn(s1["live_feeds"]["refresh_mode"], ("manual", "ttl_auto"))
                self.assertIn(s0["live_feeds"]["refresh_mode"], ("cached", "ttl_auto", "startup"))


# =====================================================================
# Godown Inventory Lot CRUD & CC Carry Tests (F6)
# =====================================================================

class E2EGodownLotTests(unittest.TestCase):
    def test_t1_24_to_26_and_t4_14_lot_lifecycle_all_asset_types(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                for atype, code in (
                    ("paddy_combine", "E2E-PADDY-1"),
                    ("rice_sella", "E2E-SELLA-1"),
                    ("rice_golden_sella", "E2E-GOLDEN-1"),
                ):
                    st, _, res = h.post_json(
                        "/api/lots",
                        {
                            "cluster": "aligarh",
                            "lot_code": code,
                            "variety": "1718",
                            "asset_type": atype,
                            "mandi_origin": "Khair Mandi (UP)",
                            "quantity_qtl": 2500,
                            "buy_price_qtl": 4580,
                            "buy_date": "2026-11-20",
                            "moisture_pct": 15.4,
                        },
                    )
                    self.assertEqual(st, 200)
                    self.assertTrue(res["ok"])
                    created = next(lt for lt in res["inventory_lots"] if lt["lot_code"] == code)
                    self.assertGreater(created["spot_market_qtl"], 0)
                    self.assertGreater(created["accrued_carry_qtl"], 0)
                    self.assertIn(
                        created["signal"],
                        ("HOLD FOR 60D RALLY", "MILL INTO GOLDEN SELLA", "LIQUIDATE & ROTATE CC"),
                    )

                    # Delete & verify removed across subsequent GET /api/intelligence
                    st_d, _, del_res = h.delete_json(f"/api/lots/{created['id']}")
                    self.assertEqual(st_d, 200)
                    self.assertFalse(any(lt["lot_code"] == code for lt in del_res["inventory_lots"]))
                    _, _, snap_after = h.get_json("/api/intelligence?cluster=aligarh")
                    self.assertFalse(any(lt["lot_code"] == code for lt in snap_after["inventory_lots"]))

                # T1-26 invalid lot id format
                st_bad, _, bad_res = h.delete_json("/api/lots/notanumber")
                self.assertEqual(st_bad, 400)
                self.assertIn("Invalid lot id", bad_res["error"])

                # T2-12 delete 0 and 999999 safely
                for missing_id in (0, 999999):
                    st_m, _, _ = h.delete_json(f"/api/lots/{missing_id}")
                    self.assertIn(st_m, (200, 404))

    def test_t2_08_to_11_and_t4_15_lot_clamps_dates_and_signal_formula(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                # Min clamps: qty < 10 -> 10, buy_price < 1000 -> 1000, bad date -> days_held >= 1
                _, _, r_min = h.post_json(
                    "/api/lots",
                    {
                        "lot_code": "E2E-MIN-CLAMP",
                        "variety": "1718",
                        "asset_type": "paddy_combine",
                        "quantity_qtl": -50,
                        "buy_price_qtl": 500,
                        "buy_date": "not-a-date",
                    },
                )
                lot_min = next(lt for lt in r_min["inventory_lots"] if lt["lot_code"] == "E2E-MIN-CLAMP")
                self.assertEqual(float(lot_min["quantity_qtl"]), 10.0)
                self.assertEqual(float(lot_min["buy_price_qtl"]), 1000.0)
                self.assertGreaterEqual(int(lot_min["days_held"]), 1)

                # Future buy_date clamp: days_held >= 1; large qty scales total lakh
                _, _, r_fut = h.post_json(
                    "/api/lots",
                    {
                        "lot_code": "E2E-FUTURE-QTY",
                        "variety": "1121",
                        "asset_type": "rice_golden_sella",
                        "quantity_qtl": 100000,
                        "buy_price_qtl": 15000,
                        "buy_date": "2099-01-01",
                    },
                )
                lot_fut = next(lt for lt in r_fut["inventory_lots"] if lt["lot_code"] == "E2E-FUTURE-QTY")
                self.assertGreaterEqual(int(lot_fut["days_held"]), 1)
                self.assertLess(float(lot_fut["unrealized_total_lakh"]), -100.0)

                # T2-11 & T4-15: Verify exact >=35.0 signal threshold invariant across all lots
                for lt in r_fut["inventory_lots"]:
                    edge = float(lt["net_60d_hold_edge_qtl"])
                    if edge >= 35.0:
                        self.assertEqual(lt["signal"], "HOLD FOR 60D RALLY")
                    elif lt["asset_type"] == "paddy_combine":
                        self.assertEqual(lt["signal"], "MILL INTO GOLDEN SELLA")
                    else:
                        self.assertEqual(lt["signal"], "LIQUIDATE & ROTATE CC")


# =====================================================================
# WhatsApp Ingestion, Boundaries, Deduplication & Retrain Tests (F7)
# =====================================================================

class E2EWhatsAppIngestTests(unittest.TestCase):
    def test_t1_27_to_28_and_t4_09_whatsapp_ingest_and_retrain(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                _, _, before_snap = h.get_json("/api/intelligence?cluster=aligarh")
                before_paddy = before_snap["dataset_summary"]["paddy_quotes_parsed"]
                before_rice = before_snap["dataset_summary"]["rice_quotes_parsed"]

                # Empty text -> 400
                st_empty, _, res_empty = h.post_json("/api/ingest-whatsapp", {"text": "   "})
                self.assertEqual(st_empty, 400)
                self.assertIn("error", res_empty)

                # Non-market prose -> 200 with 0 extracted
                st_prose, _, res_prose = h.post_json("/api/ingest-whatsapp", {"text": "Good morning team!"})
                self.assertEqual(st_prose, 200)
                self.assertEqual(res_prose["ingestion"]["paddy_extracted"], 0)
                self.assertEqual(res_prose["ingestion"]["rice_extracted"], 0)

                # Combine + Hath + Exporter Deal SMS -> extracts & retrains
                sms = (
                    "27/11/26, 11:45 am - Broker: *KHAIR MANDI-UP*\n"
                    "1718 PADDY COMBINED 4600-4760+(40)\n"
                    "1509 PADDY HATH 4650-4800+(20)\n"
                    "FRESH ARRIVAL 16000 BAGS AROUND\n\n"
                    "27/11/26, 2:15 pm - Broker: *INTERNATIONAL SMS SERVICE*\n"
                    "TODAY\nUP LINE SE\nNEW 1718 GOLDEN SELA 9680 LOAD\n"
                    "SUPPLE TEK (KS)\nKETT 33 PLUS\nQUANTITY 120 TON\nKE VYAPAR HUYE\n"
                )
                st_ok, _, res_ok = h.post_json("/api/ingest-whatsapp", {"text": sms, "cluster": "aligarh"})
                self.assertEqual(st_ok, 200)
                self.assertEqual(res_ok["ingestion"]["paddy_extracted"], 2)
                self.assertEqual(res_ok["ingestion"]["rice_extracted"], 1)
                self.assertEqual(res_ok["snapshot"]["dataset_summary"]["paddy_quotes_parsed"], before_paddy + 2)
                self.assertEqual(res_ok["snapshot"]["dataset_summary"]["rice_quotes_parsed"], before_rice + 1)

    @v2_only
    def test_t1_29_and_t4_10_whatsapp_deduplication_idempotency(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                sms = (
                    "27/11/26, 11:45 am - Broker: *KHAIR MANDI-UP*\n"
                    "1718 PADDY COMBINED 4610-4770+(35)\n"
                    "FRESH ARRIVAL 15000 BAGS\n\n"
                    "27/11/26, 2:15 pm - Broker: *INTERNATIONAL SMS SERVICE*\n"
                    "UP LINE SE\nNEW 1718 GOLDEN SELA 9690 LOAD\nSUPPLE TEK\nKE VYAPAR HUYE\n"
                )
                st1, _, r1 = h.post_json("/api/ingest-whatsapp", {"text": sms, "cluster": "aligarh"})
                self.assertEqual(st1, 200)
                p_after_1 = r1["snapshot"]["dataset_summary"]["paddy_quotes_parsed"]
                r_after_1 = r1["snapshot"]["dataset_summary"]["rice_quotes_parsed"]

                st2, _, r2 = h.post_json("/api/ingest-whatsapp", {"text": sms, "cluster": "aligarh"})
                self.assertEqual(st2, 200)
                self.assertEqual(r2["snapshot"]["dataset_summary"]["paddy_quotes_parsed"], p_after_1)
                self.assertEqual(r2["snapshot"]["dataset_summary"]["rice_quotes_parsed"], r_after_1)

    @v2_only
    def test_t1_30_and_t4_19_whatsapp_24h_ios_timestamps_and_mainpuri_saharanpur(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                sms = (
                    "27/11/26, 14:30 - Broker A: *MAINPURI MANDI-UP*\n"
                    "1718 PADDY COMBINED 4420-4560+(20)\n\n"
                    "[27/11/26, 14:35:00] Broker B: *SAHARANPUR MANDI-UP*\n"
                    "1718 PADDY COMBINED 4480-4610+(15)\n"
                )
                st, _, res = h.post_json("/api/ingest-whatsapp", {"text": sms, "cluster": "aligarh"})
                self.assertEqual(st, 200)
                self.assertEqual(res["ingestion"]["paddy_extracted"], 2)
                arb_names = [
                    str(_arb_field(r, "mandi_name", "mandi"))
                    for r in _get_arbitrage(res["snapshot"]["varieties"]["1718"])
                ]
                self.assertTrue(any("Mainpuri" in n for n in arb_names))
                self.assertTrue(any("Saharanpur" in n for n in arb_names))

    def test_t2_13_15_16_18_quote_price_spread_arrival_and_bilaspur_boundaries(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                # Batch 1: T2-13 (1999/7000 excluded, 2000-6999 included, 5999 excluded, 6000 & 13999 included)
                #        + T2-15 (wide spread > 1200 clamps min = max - 300)
                #        + T2-16 (arrival <500 * 1000 vs LAKH)
                sms_batch1 = (
                    "27/11/26, 10:00 am - B: *KHAIR MANDI-UP*\n"
                    "1718 PADDY COMBINED 1999\n"
                    "1509 PADDY COMBINED 2000-6999\n"
                    "1121 PADDY COMBINED 7000\n"
                    "FRESH ARRIVAL 25 BAGS\n\n"
                    "27/11/26, 10:10 am - B: *ALIGARH MANDI-UP*\n"
                    "1718 PADDY COMBINED 2500-4800\n"
                    "FRESH ARRIVAL 1.2 LAKH BAGS\n\n"
                    "27/11/26, 10:05 am - B: *INTERNATIONAL SMS SERVICE*\n"
                    "UP LINE SE\n1718 SELA 5999 REPORT\n1509 SELA 6000 REPORT\n1121 GOLDEN SELA 13999 REPORT\n"
                )
                st_b, _, r_b = h.post_json("/api/ingest-whatsapp", {"text": sms_batch1})
                self.assertEqual(st_b, 200)
                self.assertEqual(r_b["ingestion"]["paddy_extracted"], 2)
                self.assertEqual(r_b["ingestion"]["rice_extracted"], 2)
                q_khair = next(q for q in r_b["ingestion"]["sample_paddy"] if q["mandi_code"] == "KHAIR")
                q_aligarh = next(q for q in r_b["ingestion"]["sample_paddy"] if q["mandi_code"] == "ALIGARH")
                self.assertEqual(q_khair["arrival_bags"], 25000)
                self.assertEqual(q_aligarh["min_price"], 4500.0)
                self.assertEqual(q_aligarh["max_price"], 4800.0)
                self.assertEqual(q_aligarh["arrival_bags"], 120000)

                # Batch 2: T2-18 (Bilaspur CG excluded vs Bilaspur UP included)
                sms_bilaspur = (
                    "27/11/26, 10:25 am - B: *BILASPUR MANDI-CG*\n1718 PADDY COMBINED 4200\n\n"
                    "27/11/26, 10:30 am - B: *BILASPUR MANDI-UP*\n1718 PADDY COMBINED 4450\n"
                )
                _, _, r_bil = h.post_json("/api/ingest-whatsapp", {"text": sms_bilaspur})
                self.assertEqual(r_bil["ingestion"]["paddy_extracted"], 1)
                self.assertEqual(r_bil["ingestion"]["sample_paddy"][0]["mandi_code"], "BILASPUR_UP")

    @v2_only
    def test_t2_14_range_without_delta_suffix_not_parsed_as_negative_change(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                sms = "27/11/26, 11:00 am - B: *KHAIR MANDI-UP*\n1718 PADDY COMBINED 4400-4550\n"
                st, _, res = h.post_json("/api/ingest-whatsapp", {"text": sms})
                self.assertEqual(st, 200)
                self.assertEqual(res["ingestion"]["sample_paddy"][0]["price_change"], 0.0)

    @v2_only
    def test_t2_17_post_anchor_future_date_and_contiguous_daily_series(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                sms = "15/12/26, 11:00 am - B: *KHAIR MANDI-UP*\n1718 PADDY COMBINED 4650-4790+(40)\n"
                st, _, res = h.post_json("/api/ingest-whatsapp", {"text": sms})
                self.assertEqual(st, 200)
                snap = res["snapshot"]
                latest_d = snap.get("latest_market_date") or snap["as_of_market_date"]
                self.assertGreaterEqual(latest_d, "2026-12-15")
                hist = snap["varieties"]["1718"]["history"]
                dates = [dt.date.fromisoformat(row["date"]) for row in hist[-25:]]
                for i in range(1, len(dates)):
                    self.assertEqual((dates[i] - dates[i - 1]).days, 1, f"Gap between {dates[i-1]} and {dates[i]}")

    def test_t2_28_large_100_message_batch_ingest(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=True) as h:
                blocks = []
                for idx in range(105):
                    hr = 9 + (idx // 30)
                    mn = idx % 60
                    blocks.append(
                        f"27/11/26, {hr}:{mn:02d} am - Broker{idx}: *KHAIR MANDI-UP*\n"
                        f"1718 PADDY COMBINED {4500 + (idx % 40)}-{4650 + (idx % 40)}\n"
                    )
                st, _, res = h.post_json("/api/ingest-whatsapp", {"text": "\n".join(blocks)})
                self.assertEqual(st, 200)
                self.assertGreaterEqual(res["ingestion"]["paddy_extracted"], 100)
                self.assertLessEqual(len(res["snapshot"]["recent_deals"]), 45)
                self.assertLessEqual(len(res["snapshot"]["market_events"]), 25)


# =====================================================================
# Cold-Start & Morning Brief Tests
# =====================================================================

class E2EColdStartTests(unittest.TestCase):
    def test_t4_20_container_cold_start_empty_db_initialization(self) -> None:
        with mock.patch("urllib.request.urlopen", side_effect=_failing_urlopen):
            with EphemeralServerHarness(copy_seed=False) as h:
                self.assertFalse(os.path.exists(h.db_path))
                stats = rebuild_database(force=False, db_path=h.db_path)
                self.assertGreater(stats["paddy_quotes"], 2500)
                self.assertGreater(stats["rice_quotes"], 1200)

                st_h, _, health = h.get_json("/api/health")
                self.assertEqual(st_h, 200)
                self.assertTrue(health["ok"])

                st_i, _, snap = h.get_json("/api/intelligence?cluster=aligarh")
                self.assertEqual(st_i, 200)
                self.assertGreater(snap["dataset_summary"]["paddy_quotes_parsed"], 2500)
                if STRICT_V2:
                    brief = snap.get("morning_brief", {})
                    self.assertEqual(len(brief.get("summary_lines", [])), 3)


if __name__ == "__main__":
    unittest.main()
