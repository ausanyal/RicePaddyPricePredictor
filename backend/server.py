"""
High-Performance Threaded HTTP Server & REST API for the
Western UP Basmati Paddy & Rice Intelligence Terminal.
"""

from __future__ import annotations

import datetime as dt
import json
import mimetypes
import os
import threading
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional

from .database import DB_PATH, get_connection, ingest_live_whatsapp_text, rebuild_database
from .forecaster import (
    build_full_intelligence_snapshot,
    compute_crush_margin,
    compute_mandi_arbitrage_table,
)
from .historical_scraper import sync_live_internet_feeds

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")

_CACHE_LOCK = threading.Lock()
_CACHED_BASE_SNAPSHOT: Optional[Dict[str, Any]] = None
_CACHED_LIVE_FEEDS: Optional[Dict[str, Any]] = None


def get_cached_snapshot(cluster: str = "aligarh", force_retrain: bool = False) -> Dict[str, Any]:
    global _CACHED_BASE_SNAPSHOT, _CACHED_LIVE_FEEDS
    if cluster not in ("aligarh", "bulandshahr", "mathura", "bareilly"):
        cluster = "aligarh"

    with _CACHE_LOCK:
        if _CACHED_BASE_SNAPSHOT is None or force_retrain:
            _CACHED_BASE_SNAPSHOT = build_full_intelligence_snapshot("aligarh", DB_PATH)
        if _CACHED_LIVE_FEEDS is None:
            _CACHED_LIVE_FEEDS = sync_live_internet_feeds(timeout_sec=1.8)

        # Clone shallow top-level and update cluster-specific freight/arbitrage + godown lots fast
        base = dict(_CACHED_BASE_SNAPSHOT)
        conn = get_connection(DB_PATH)
        varieties_copy = {}
        for var, vdata in base["varieties"].items():
            vc = dict(vdata)
            vc["mandi_arbitrage"] = compute_mandi_arbitrage_table(conn, var, cluster)
            varieties_copy[var] = vc

        # Refresh inventory lots dynamically
        lots = [dict(r) for r in conn.execute("SELECT * FROM inventory_lots ORDER BY id DESC").fetchall()]
        today_d = dt.date(2026, 11, 27)
        enriched_lots = []
        col_map = {
            "paddy_combine": "paddy_combine_up",
            "rice_sella": "rice_sella_up",
            "rice_golden_sella": "rice_golden_sella_up",
        }
        for lt in lots:
            var = lt["variety"] if lt["variety"] in varieties_copy else "1718"
            atype = lt["asset_type"]
            f_obj = varieties_copy[var]["forecasts"][col_map.get(atype, "paddy_combine_up")]
            spot_now = f_obj["spot_price"]
            pred_60d = f_obj["horizons"]["60d"]["p50_base"]
            try:
                b_date = dt.date.fromisoformat(lt["buy_date"])
            except ValueError:
                b_date = today_d - dt.timedelta(days=15)
            days_held = max(1, (today_d - b_date).days)
            buy_p = float(lt["buy_price_qtl"])
            qty = float(lt["quantity_qtl"])
            accrued_carry_qtl = round(buy_p * 0.105 * (days_held / 365.0) + 0.40 * days_held, 1)
            future_60d_carry_qtl = round(spot_now * 0.105 * (60.0 / 365.0) + 0.40 * 60.0, 1)
            expected_60d_gain_qtl = round(pred_60d - spot_now, 1)
            unrealized_net_qtl = round(spot_now - buy_p - accrued_carry_qtl, 1)
            unrealized_total_lakh = round((unrealized_net_qtl * qty) / 100000.0, 2)
            hold_edge = round(expected_60d_gain_qtl - future_60d_carry_qtl, 1)
            lot_signal = (
                "HOLD FOR 60D RALLY"
                if hold_edge >= 35.0
                else ("MILL INTO GOLDEN SELLA" if atype == "paddy_combine" else "LIQUIDATE & ROTATE CC")
            )
            enriched_lots.append({
                **lt,
                "days_held": days_held,
                "spot_market_qtl": spot_now,
                "accrued_carry_qtl": accrued_carry_qtl,
                "unrealized_net_qtl": unrealized_net_qtl,
                "unrealized_total_lakh": unrealized_total_lakh,
                "pred_60d_qtl": pred_60d,
                "future_60d_carry_qtl": future_60d_carry_qtl,
                "net_60d_hold_edge_qtl": hold_edge,
                "signal": lot_signal,
            })

        conn.close()
        base["mill_cluster"] = cluster
        base["varieties"] = varieties_copy
        base["inventory_lots"] = enriched_lots
        base["live_feeds"] = _CACHED_LIVE_FEEDS
        return base


class BasmatiRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet clean logging
        pass

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _read_json_body(self) -> Dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        return json.loads(raw) if raw.strip() else {}

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({"ok": True, "service": "PaddyRicePredictor-WesternUP"})
            return

        if path == "/api/intelligence":
            cluster = (qs.get("cluster", ["aligarh"])[0] or "aligarh").lower()
            snap = get_cached_snapshot(cluster=cluster, force_retrain=False)
            self._send_json(snap)
            return

        # Static Frontend Routing
        rel = "index.html" if path in ("/", "/index.html") else path.lstrip("/")
        safe_path = os.path.normpath(os.path.join(FRONTEND_DIR, rel))
        if not safe_path.startswith(FRONTEND_DIR) or not os.path.isfile(safe_path):
            safe_path = os.path.join(FRONTEND_DIR, "index.html")
            if not os.path.isfile(safe_path):
                self._send_json({"error": "Frontend not found"}, status=404)
                return

        ctype, _ = mimetypes.guess_type(safe_path)
        if safe_path.endswith(".js"):
            ctype = "application/javascript; charset=utf-8"
        elif safe_path.endswith(".css"):
            ctype = "text/css; charset=utf-8"
        elif safe_path.endswith(".html"):
            ctype = "text/html; charset=utf-8"

        with open(safe_path, "rb") as f:
            content = f.read()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", ctype or "application/octet-stream")
        self.send_header("Content-Length", str(len(content)))
        self.send_header("Cache-Control", "no-cache")
        self.end_headers()
        self.wfile.write(content)

    def do_POST(self) -> None:
        global _CACHED_LIVE_FEEDS
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path

        try:
            data = self._read_json_body()
        except Exception as exc:
            self._send_json({"error": f"Invalid JSON: {exc}"}, status=400)
            return

        if path == "/api/crush-simulate":
            variety = str(data.get("variety", "1718"))
            if variety not in ("1718", "1121", "1509"):
                variety = "1718"
            paddy_p = float(data.get("paddy_price", 4500.0))
            sella_p = float(data.get("sella_price", 8850.0))
            golden_p = float(data.get("golden_price", 9550.0))
            overrides = data.get("overrides") or {}
            res = compute_crush_margin(variety, paddy_p, sella_p, golden_p, overrides)
            self._send_json(res)
            return

        if path == "/api/ingest-whatsapp":
            raw_text = str(data.get("text", "")).strip()
            if not raw_text:
                self._send_json({"error": "Please paste WhatsApp market text to ingest."}, status=400)
                return
            summary = ingest_live_whatsapp_text(raw_text, DB_PATH)
            cluster = str(data.get("cluster", "aligarh"))
            snap = get_cached_snapshot(cluster=cluster, force_retrain=True)
            self._send_json({"ingestion": summary, "snapshot": snap})
            return

        if path == "/api/sync-live":
            feeds = sync_live_internet_feeds(timeout_sec=4.0)
            with _CACHE_LOCK:
                _CACHED_LIVE_FEEDS = feeds
            cluster = str(data.get("cluster", "aligarh"))
            snap = get_cached_snapshot(cluster=cluster, force_retrain=False)
            self._send_json({"live_feeds": feeds, "snapshot": snap})
            return

        if path == "/api/lots":
            lot_code = str(data.get("lot_code") or f"LOT-{dt.datetime.now().strftime('%H%M%S')}").strip()
            variety = str(data.get("variety", "1718"))
            asset_type = str(data.get("asset_type", "paddy_combine"))
            mandi_origin = str(data.get("mandi_origin", "Khair Mandi (UP)")).strip()
            qty = max(10.0, float(data.get("quantity_qtl", 1000.0)))
            buy_p = max(1000.0, float(data.get("buy_price_qtl", 4450.0)))
            buy_date = str(data.get("buy_date") or "2026-11-27")
            moist = float(data.get("moisture_pct", 15.5))
            notes = str(data.get("notes", "")).strip()

            conn = get_connection(DB_PATH)
            conn.execute(
                """
                INSERT INTO inventory_lots (
                    created_at, lot_code, variety, asset_type, mandi_origin,
                    quantity_qtl, buy_price_qtl, buy_date, moisture_pct, notes
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    dt.datetime.now().isoformat(timespec="seconds"),
                    lot_code, variety, asset_type, mandi_origin,
                    qty, buy_p, buy_date, moist, notes,
                ),
            )
            conn.commit()
            conn.close()
            cluster = str(data.get("cluster", "aligarh"))
            snap = get_cached_snapshot(cluster=cluster, force_retrain=False)
            self._send_json({"ok": True, "inventory_lots": snap["inventory_lots"]})
            return

        self._send_json({"error": "Unknown endpoint"}, status=404)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        if parsed.path.startswith("/api/lots/"):
            try:
                lot_id = int(parsed.path.rsplit("/", 1)[-1])
            except ValueError:
                self._send_json({"error": "Invalid lot id"}, status=400)
                return
            conn = get_connection(DB_PATH)
            conn.execute("DELETE FROM inventory_lots WHERE id = ?", (lot_id,))
            conn.commit()
            conn.close()
            snap = get_cached_snapshot(cluster="aligarh", force_retrain=False)
            self._send_json({"ok": True, "inventory_lots": snap["inventory_lots"]})
            return
        self._send_json({"error": "Not found"}, status=404)


def run_server(host: Optional[str] = None, port: Optional[int] = None) -> None:
    bind_host = host or os.environ.get("HOST", "0.0.0.0")
    bind_port = port or int(os.environ.get("PORT", "8080"))

    rebuild_database(force=False, db_path=DB_PATH)
    httpd = ThreadingHTTPServer((bind_host, bind_port), BasmatiRequestHandler)
    print(f"Basmati Intelligence Server listening on http://{bind_host}:{bind_port}", flush=True)

    # Warm ML forecast cache asynchronously right after socket bind so Cloud Run startup probe passes in <50ms
    threading.Thread(
        target=lambda: get_cached_snapshot("aligarh", force_retrain=True),
        daemon=True,
    ).start()

    httpd.serve_forever()


if __name__ == "__main__":
    import sys
    cli_port = int(sys.argv[1]) if len(sys.argv) > 1 else None
    run_server(port=cli_port)
