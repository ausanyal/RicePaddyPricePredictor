"""
High-Performance Threaded HTTP Server & REST API for the
Western UP Basmati Paddy & Rice Intelligence Terminal.
"""

from __future__ import annotations

import copy
import datetime as dt
import json
import math
import mimetypes
import os
import threading
import time
import urllib.parse
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any, Dict, Optional, Tuple

from .cloud_state import decode_base64_image, ocr_whatsapp_images
from .database import (
    DB_PATH,
    DB_WRITE_LOCK,
    get_connection,
    get_db_epoch,
    get_db_source_stats,
    ingest_live_whatsapp_text,
    persist_live_market_updates,
    rebuild_database,
    sync_cloud_state_if_enabled,
)
from .forecaster import (
    build_full_intelligence_snapshot,
    compute_crush_margin,
    compute_mandi_arbitrage_table,
    compute_morning_brief,
    compute_reverse_export_parity,
)
from .historical_scraper import SNTC_BENCHMARKS_2026_11_27
from .live_sources import sync_all_live_sources

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
FRONTEND_DIR = os.path.join(BASE_DIR, "frontend")
FRONTEND_REALPATH = os.path.realpath(FRONTEND_DIR)
MAX_BODY_BYTES = 2 * 1024 * 1024  # 2 MiB max JSON payload
MAX_IMAGE_BODY_BYTES = 18 * 1024 * 1024  # 18 MiB max multi-screenshot OCR payload
VALID_VARIETIES = ("1718", "1121", "1509")
VALID_ASSET_TYPES = ("paddy_combine", "rice_sella", "rice_golden_sella")


class PayloadTooLargeError(ValueError):
    pass


def resolve_frontend_path(url_path: str) -> Optional[str]:
    """Resolve static frontend file strictly inside FRONTEND_REALPATH (prevents sibling-prefix bypass)."""
    rel = "index.html" if url_path in ("/", "/index.html") else url_path.lstrip("/")
    if "\x00" in rel:
        return None
    candidate = os.path.realpath(os.path.join(FRONTEND_REALPATH, rel))
    if candidate != FRONTEND_REALPATH and not candidate.startswith(FRONTEND_REALPATH + os.sep):
        return None
    if not os.path.isfile(candidate):
        return None
    return candidate


def _optional_variety(val: Any) -> Optional[str]:
    s = str(val or "").strip()
    return s if s in VALID_VARIETIES else None

CLUSTER_LABELS: Dict[str, str] = {
    "aligarh": "Aligarh / Khair / Hathras",
    "bulandshahr": "Bulandshahr / Hapur / Jahangirabad",
    "mathura": "Mathura / Kosi Kalan / Agra",
    "bareilly": "Bareilly / Sambhal / Shahjahanpur",
}

LIVE_SYNC_TTL_SECONDS = int(os.environ.get("LIVE_SYNC_TTL_SECONDS", "1200"))

_CACHE_LOCK = threading.Lock()
_SYNC_LOCK = threading.Lock()
_CACHED_BASE_SNAPSHOT: Optional[Dict[str, Any]] = None
_CACHED_SNAPSHOT_EPOCH: int = 0
_CACHED_LIVE_FEEDS: Optional[Dict[str, Any]] = None
_LAST_LIVE_SYNC_AT: float = 0.0


def _perform_live_sync(
    timeout_sec: float = 2.5,
    refresh_mode: str = "manual",
) -> Tuple[Dict[str, Any], Dict[str, Any]]:
    """
    Thread-safe live sync across FX, Weather, Public Mandi, and SNTC outside _CACHE_LOCK.
    Persists newly fetched market quotes into SQLite and invalidates snapshot cache on change.
    """
    global _CACHED_BASE_SNAPSHOT, _CACHED_LIVE_FEEDS, _LAST_LIVE_SYNC_AT

    with _SYNC_LOCK:
        if refresh_mode in ("ttl_auto", "startup"):
            with _CACHE_LOCK:
                already_fresh = _CACHED_LIVE_FEEDS is not None and (
                    refresh_mode == "startup"
                    or (time.monotonic() - _LAST_LIVE_SYNC_AT) < LIVE_SYNC_TTL_SECONDS
                )
                if already_fresh:
                    cached_feeds = copy.deepcopy(_CACHED_LIVE_FEEDS or {})
                    cached_feeds["refresh_mode"] = "cached"
                    return cached_feeds, {
                        "new_paddy_quotes": 0,
                        "new_rice_quotes": 0,
                        "series_rows_updated": 0,
                        "affected_dates": [],
                        "data_changed": False,
                    }

        db_stats = get_db_source_stats(DB_PATH)
        sync_bundle = sync_all_live_sources(
            timeout_sec=timeout_sec,
            refresh_mode=refresh_mode,
            db_stats=db_stats,
            fallback_fx=db_stats.get("latest_fx_rate", 92.99),
            fallback_fx_date=db_stats.get("latest_fx_date", "2026-11-27"),
            fallback_sntc=SNTC_BENCHMARKS_2026_11_27,
        )
        persist_stats = persist_live_market_updates(sync_bundle, DB_PATH)
        feeds = copy.deepcopy(sync_bundle["feeds"])

        with _CACHE_LOCK:
            _CACHED_LIVE_FEEDS = copy.deepcopy(feeds)
            _LAST_LIVE_SYNC_AT = time.monotonic()
            if persist_stats["data_changed"]:
                _CACHED_BASE_SNAPSHOT = None

        return feeds, persist_stats


def _parse_finite_float(
    val: Any,
    default: float,
    name: str,
    min_val: Optional[float] = None,
    max_val: Optional[float] = None,
) -> float:
    if val is None:
        return default
    if isinstance(val, bool):
        raise ValueError(f"{name} must be numeric")
    num = float(val)
    if not math.isfinite(num):
        raise ValueError(f"{name} must be finite")
    if min_val is not None and num < min_val:
        raise ValueError(f"{name} must be >= {min_val}")
    if max_val is not None and num > max_val:
        raise ValueError(f"{name} must be <= {max_val}")
    return num


def _parse_query_float(
    qs: Dict[str, list],
    key: str,
    default: Optional[float],
    min_val: float,
    max_val: float,
) -> Optional[float]:
    vals = qs.get(key)
    if not vals or vals[0].strip() == "":
        return default
    raw = vals[0].strip()
    try:
        num = float(raw)
    except ValueError as exc:
        raise ValueError(f"Query parameter '{key}' must be numeric") from exc
    if not math.isfinite(num):
        raise ValueError(f"Query parameter '{key}' must be finite")
    if num < min_val or num > max_val:
        raise ValueError(f"Query parameter '{key}' must be between {min_val} and {max_val}")
    return num


def _parse_arb_fob_params(
    qs: Dict[str, list],
    data: Optional[Dict[str, Any]] = None,
) -> Tuple[Optional[float], Optional[float], Optional[float], float]:
    d = data or {}
    if "moisture" in d and d["moisture"] is not None:
        moisture: Optional[float] = _parse_finite_float(d["moisture"], 14.0, "moisture", 0.0, 45.0)
    else:
        moisture = _parse_query_float(qs, "moisture", None, 0.0, 45.0)

    if "bardana" in d and d["bardana"] is not None:
        bardana: Optional[float] = _parse_finite_float(d["bardana"], 0.0, "bardana", 0.0, 500.0)
    else:
        bardana = _parse_query_float(qs, "bardana", None, 0.0, 500.0)

    if "target_fob" in d and d["target_fob"] is not None:
        target_fob: Optional[float] = _parse_finite_float(d["target_fob"], 0.0, "target_fob", 100.0, 5000.0)
    else:
        target_fob = _parse_query_float(qs, "target_fob", None, 100.0, 5000.0)

    if "freight_port" in d and d["freight_port"] is not None:
        freight_port = _parse_finite_float(d["freight_port"], 520.0, "freight_port", 0.0, 3000.0)
    else:
        fp_q = _parse_query_float(qs, "freight_port", 520.0, 0.0, 3000.0)
        freight_port = 520.0 if fp_q is None else float(fp_q)

    return moisture, bardana, target_fob, freight_port


def get_cached_snapshot(
    cluster: str = "aligarh",
    force_retrain: bool = False,
    live_feeds_override: Optional[Dict[str, Any]] = None,
    moisture: Optional[float] = None,
    bardana: Optional[float] = None,
    target_fob: Optional[float] = None,
    freight_port: float = 520.0,
    selected_variety: Optional[str] = None,
    min_db_epoch: Optional[int] = None,
) -> Dict[str, Any]:
    global _CACHED_BASE_SNAPSHOT, _CACHED_SNAPSHOT_EPOCH, _CACHED_LIVE_FEEDS
    if cluster not in CLUSTER_LABELS:
        cluster = "aligarh"

    if live_feeds_override is None and _CACHED_LIVE_FEEDS is None:
        _perform_live_sync(timeout_sec=2.0, refresh_mode="startup")

    req_epoch = get_db_epoch() if min_db_epoch is None else int(min_db_epoch)

    with _CACHE_LOCK:
        need_build = (
            _CACHED_BASE_SNAPSHOT is None
            or _CACHED_SNAPSHOT_EPOCH < req_epoch
            or (force_retrain and min_db_epoch is None)
        )
        if need_build:
            snap_epoch = get_db_epoch()
            _CACHED_BASE_SNAPSHOT = build_full_intelligence_snapshot("aligarh", DB_PATH)
            _CACHED_SNAPSHOT_EPOCH = snap_epoch

        # Clone shallow top-level and dynamically overlay cluster/moisture/bardana/export/lots without mutating cache
        base = dict(_CACHED_BASE_SNAPSHOT)
        feeds_out = copy.deepcopy(
            live_feeds_override if live_feeds_override is not None else (_CACHED_LIVE_FEEDS or {})
        )
        live_fx = float(feeds_out.get("usd_inr") or 0.0)
        moisture_val = 14.0 if moisture is None else float(moisture)
        bardana_val = 0.0 if bardana is None else float(bardana)
        arb_overrides: Dict[str, float] = {
            "moisture_pct": moisture_val,
            "packaging_qtl": 48.0 + bardana_val,
        }

        conn = get_connection(DB_PATH)
        try:
            varieties_copy: Dict[str, Any] = {}
            for var, vdata in base["varieties"].items():
                vc = dict(vdata)
                arb_rows = compute_mandi_arbitrage_table(
                    conn,
                    var,
                    cluster,
                    moisture_pct=moisture_val,
                    bardana_per_qtl=bardana_val,
                )
                vc["mandi_arbitrage"] = arb_rows
                vc["arbitrage"] = arb_rows

                f_obj = vdata["forecasts"]
                p_spot = float(f_obj["paddy_combine_up"]["spot_price"])
                s_spot = float(f_obj["rice_sella_up"]["spot_price"])
                g_spot = float(f_obj["rice_golden_sella_up"]["spot_price"])
                usd_inr_val = live_fx if live_fx > 0.0 else float(vdata["export_netback"]["usd_inr"])

                nb = compute_reverse_export_parity(
                    var,
                    p_spot,
                    s_spot,
                    g_spot,
                    usd_inr=usd_inr_val,
                    target_fob_usd_mt=target_fob,
                    port_freight_inr=freight_port,
                    overrides=arb_overrides,
                )
                vc["export_netback"] = nb
                vc["crush"] = dict(vdata["crush"])
                vc["crush"]["export_netback"] = dict(nb)
                varieties_copy[var] = vc

            # Refresh inventory lots dynamically against live wall-clock date
            lots = [dict(r) for r in conn.execute("SELECT * FROM inventory_lots ORDER BY id DESC").fetchall()]
        finally:
            conn.close()

        today_d = dt.date.today()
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

        base["latest_market_date"] = base["as_of_market_date"]
        base["mill_cluster"] = cluster
        base["cluster"] = {"id": cluster, "label": CLUSTER_LABELS[cluster]}
        base["mandi_clusters"] = [{"id": k, "label": v} for k, v in CLUSTER_LABELS.items()]
        base["varieties"] = varieties_copy
        base["inventory_lots"] = enriched_lots
        base["live_feeds"] = feeds_out
        morning_brief_by_variety = {
            v: compute_morning_brief(varieties_copy, enriched_lots, selected_variety=v)
            for v in VALID_VARIETIES
        }
        base["morning_brief_by_variety"] = morning_brief_by_variety
        base["morning_brief"] = (
            morning_brief_by_variety[selected_variety]
            if selected_variety in morning_brief_by_variety
            else compute_morning_brief(
                varieties_copy,
                enriched_lots,
                selected_variety=selected_variety,
            )
        )
        base["query_params"] = {
            "cluster": cluster,
            "variety": selected_variety or "1718",
            "moisture": moisture_val,
            "bardana": bardana_val,
            "target_fob": target_fob,
            "freight_port": freight_port,
        }
        return base


class BasmatiRequestHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args: Any) -> None:
        # Quiet clean logging
        pass

    def _send_json(self, payload: Any, status: int = 200) -> None:
        body = json.dumps(payload, ensure_ascii=False, allow_nan=False).encode("utf-8")
        try:
            self.send_response(status)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.end_headers()
            self.wfile.write(body)
        except (BrokenPipeError, ConnectionResetError):
            self.close_connection = True

    def _read_request_body_raw(self, max_bytes: int) -> bytes:
        raw_len = (self.headers.get("Content-Length", "0") or "0").strip()
        try:
            length = int(raw_len)
        except ValueError as exc:
            raise ValueError("Invalid Content-Length header") from exc
        if length < 0:
            raise ValueError("Content-Length must be >= 0")
        if length > max_bytes:
            raise PayloadTooLargeError(f"Request body exceeds {max_bytes} bytes limit")
        if length == 0:
            return b""
        return self.rfile.read(length)

    def _read_json_body(self, max_bytes: int = MAX_BODY_BYTES) -> Dict[str, Any]:
        raw_bytes = self._read_request_body_raw(max_bytes)
        if not raw_bytes:
            return {}
        raw = raw_bytes.decode("utf-8", errors="replace")
        parsed = json.loads(raw) if raw.strip() else {}
        if not isinstance(parsed, dict):
            raise ValueError("JSON body must be an object")
        return parsed

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({"ok": True, "service": "PaddyRicePredictor-WesternUP"})
            return

        if path == "/api/intelligence":
            try:
                cluster = (qs.get("cluster", ["aligarh"])[0] or "aligarh").strip().lower()
                raw_var = (qs.get("variety", [""])[0] or "").strip()
                selected_variety = raw_var if raw_var in ("1718", "1121", "1509") else None
                moisture = _parse_query_float(qs, "moisture", None, 0.0, 45.0)
                bardana = _parse_query_float(qs, "bardana", None, 0.0, 500.0)
                target_fob = _parse_query_float(qs, "target_fob", None, 100.0, 5000.0)
                freight_port = _parse_query_float(qs, "freight_port", 520.0, 0.0, 3000.0)
            except ValueError as exc:
                self._send_json({"error": str(exc)}, status=400)
                return

            refresh = (qs.get("refresh", ["0"])[0] or "0").lower() in ("1", "true", "yes")
            with _CACHE_LOCK:
                ttl_expired = (_CACHED_LIVE_FEEDS is None) or (
                    (time.monotonic() - _LAST_LIVE_SYNC_AT) >= LIVE_SYNC_TTL_SECONDS
                )

            if refresh or ttl_expired:
                feeds, persist_stats = _perform_live_sync(
                    timeout_sec=2.2,
                    refresh_mode="manual" if refresh else "ttl_auto",
                )
                snap = get_cached_snapshot(
                    cluster=cluster,
                    force_retrain=bool(persist_stats["data_changed"]),
                    live_feeds_override=feeds,
                    moisture=moisture,
                    bardana=bardana,
                    target_fob=target_fob,
                    freight_port=float(freight_port if freight_port is not None else 520.0),
                    selected_variety=selected_variety,
                )
            else:
                with _CACHE_LOCK:
                    cached_feeds = copy.deepcopy(_CACHED_LIVE_FEEDS or {})
                cached_feeds["refresh_mode"] = "cached"
                snap = get_cached_snapshot(
                    cluster=cluster,
                    force_retrain=False,
                    live_feeds_override=cached_feeds,
                    moisture=moisture,
                    bardana=bardana,
                    target_fob=target_fob,
                    freight_port=float(freight_port if freight_port is not None else 520.0),
                    selected_variety=selected_variety,
                )

            self._send_json(snap)
            return

        # Static Frontend Routing (strictly confined to FRONTEND_REALPATH + os.sep)
        decoded_path = urllib.parse.unquote(path)
        safe_path = resolve_frontend_path(decoded_path)
        if safe_path is None:
            safe_path = os.path.join(FRONTEND_REALPATH, "index.html")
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
        global _CACHED_BASE_SNAPSHOT, _CACHED_LIVE_FEEDS
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/webhook/whatsapp":
            expected_tok = (os.environ.get("WHATSAPP_WEBHOOK_TOKEN") or "").strip()
            if expected_tok:
                supplied_tok = (
                    self.headers.get("X-Webhook-Token")
                    or (qs.get("token", [""])[0] if qs.get("token") else "")
                ).strip()
                if supplied_tok != expected_tok:
                    self._send_json({"error": "Invalid webhook token"}, status=401)
                    return
            try:
                raw_b = self._read_request_body_raw(MAX_BODY_BYTES)
                ctype = (self.headers.get("Content-Type") or "").lower()
                if "application/x-www-form-urlencoded" in ctype:
                    form = urllib.parse.parse_qs(raw_b.decode("utf-8", errors="replace"))
                    msg_text = str((form.get("Body") or form.get("text") or form.get("message") or [""])[0]).strip()
                else:
                    body_obj = json.loads(raw_b.decode("utf-8", errors="replace")) if raw_b.strip() else {}
                    if not isinstance(body_obj, dict):
                        raise ValueError("Webhook payload must be a JSON object or form body")
                    msg_text = str(body_obj.get("text") or body_obj.get("Body") or body_obj.get("message") or "").strip()
                if not msg_text:
                    self._send_json({"error": "Missing WhatsApp message text/Body"}, status=400)
                    return
                summary = ingest_live_whatsapp_text(msg_text, DB_PATH)
                has_new = bool(
                    summary["paddy_extracted"] > 0
                    or summary["rice_extracted"] > 0
                    or summary["events_extracted"] > 0
                )
                if has_new:
                    db_stats = get_db_source_stats(DB_PATH)
                    with _CACHE_LOCK:
                        _CACHED_BASE_SNAPSHOT = None
                        if _CACHED_LIVE_FEEDS is not None:
                            wa_meta = _CACHED_LIVE_FEEDS.setdefault("sources", {}).setdefault("whatsapp_local", {})
                            wa_meta["status"] = "live"
                            wa_meta["synced_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                            wa_meta["as_of_date"] = db_stats["latest_whatsapp_date"]
                            wa_meta["detail"] = (
                                f"SQLite WhatsApp/broker corpus ({db_stats['whatsapp_quote_count']} quotes; "
                                f"{db_stats['live_drop_count']} live drops)"
                            )
                            wa_meta["error"] = None
                            wa_meta["records_count"] = db_stats["whatsapp_quote_count"]
                self._send_json({"ok": True, "ingestion": summary})
                return
            except PayloadTooLargeError as exc:
                self.close_connection = True
                self._send_json({"error": str(exc)}, status=413)
                return
            except Exception as exc:
                self._send_json({"error": f"Webhook ingestion error: {exc}"}, status=400)
                return

        body_limit = MAX_IMAGE_BODY_BYTES if path == "/api/ingest-whatsapp-image" else MAX_BODY_BYTES
        try:
            data = self._read_json_body(max_bytes=body_limit)
        except PayloadTooLargeError as exc:
            self.close_connection = True
            self._send_json({"error": str(exc)}, status=413)
            return
        except Exception as exc:
            self._send_json({"error": f"Invalid JSON: {exc}"}, status=400)
            return

        if path == "/api/crush-simulate":
            try:
                variety = str(data.get("variety", "1718"))
                if variety not in VALID_VARIETIES:
                    variety = "1718"
                paddy_p = _parse_finite_float(data.get("paddy_price"), 4500.0, "paddy_price", 0.0, 1_000_000.0)
                sella_p = _parse_finite_float(data.get("sella_price"), 8850.0, "sella_price", 0.0, 1_000_000.0)
                golden_p = _parse_finite_float(data.get("golden_price"), 9550.0, "golden_price", 0.0, 1_000_000.0)

                raw_overrides = data.get("overrides")
                if raw_overrides is None:
                    raw_overrides = {}
                if not isinstance(raw_overrides, dict):
                    raise ValueError("overrides must be a JSON object")

                overrides: Dict[str, float] = {}
                for ok, ov in raw_overrides.items():
                    if ov is None:
                        continue
                    key_s = str(ok)
                    val_f = _parse_finite_float(ov, 0.0, f"overrides.{key_s}", 0.0, 1_000_000.0)
                    overrides[key_s] = val_f

                top_level_map = {
                    "rice_yield_pct": "sella_head_pct",
                    "golden_yield_pct": "golden_sella_head_pct",
                    "moisture_pct": "moisture_pct",
                    "bardana_per_qtl": "packaging_qtl",
                    "bran_rate": "bran_rate_kg",
                    "husk_rate": "husk_rate_kg",
                    "broken_rate": "broken_rate",
                    "rejection_pct": "rejection_pct",
                }
                top_bounds = {
                    "rice_yield_pct": (0.0, 100.0),
                    "golden_yield_pct": (0.0, 100.0),
                    "moisture_pct": (0.0, 50.0),
                    "rejection_pct": (0.0, 100.0),
                }
                for top_k, ov_k in top_level_map.items():
                    if top_k in data and data[top_k] is not None:
                        lo, hi = top_bounds.get(top_k, (0.0, 1_000_000.0))
                        val = _parse_finite_float(data[top_k], 0.0, top_k, lo, hi)
                        if ov_k not in overrides:
                            overrides[ov_k] = val

                if "hold_days" in data and data["hold_days"] is not None:
                    hold_days_val = _parse_finite_float(data["hold_days"], 30.0, "hold_days", 0.0, 3650.0)
                    if "hold_months" not in overrides:
                        overrides["hold_months"] = hold_days_val / 30.0

                for pct_key in (
                    "sella_head_pct",
                    "golden_sella_head_pct",
                    "rejection_pct",
                    "mandi_tax_pct",
                    "arthiya_pct",
                ):
                    if pct_key in overrides and not (0.0 <= overrides[pct_key] <= 100.0):
                        raise ValueError(f"overrides.{pct_key} must be between 0 and 100")
                if "moisture_pct" in overrides and not (0.0 <= overrides["moisture_pct"] <= 50.0):
                    raise ValueError("overrides.moisture_pct must be between 0 and 50")
                if "hold_months" in overrides and not (0.0 <= overrides["hold_months"] <= 120.0):
                    raise ValueError("overrides.hold_months must be between 0 and 120")
                if "cc_interest_pa" in overrides and not (0.0 <= overrides["cc_interest_pa"] <= 200.0):
                    raise ValueError("overrides.cc_interest_pa must be between 0 and 200")

                target_fob: Optional[float] = None
                if "target_fob_usd_mt" in data and data["target_fob_usd_mt"] is not None:
                    target_fob = _parse_finite_float(data["target_fob_usd_mt"], 0.0, "target_fob_usd_mt", None, 100_000.0)
                    if target_fob <= 0.0:
                        raise ValueError("target_fob_usd_mt must be > 0")

                port_freight = _parse_finite_float(data.get("port_freight_inr"), 520.0, "port_freight_inr", 0.0, 100_000.0)

                if "usd_inr" in data and data["usd_inr"] is not None:
                    usd_inr = _parse_finite_float(data["usd_inr"], 92.99, "usd_inr", None, 1000.0)
                    if usd_inr <= 0.0:
                        raise ValueError("usd_inr must be > 0")
                else:
                    with _CACHE_LOCK:
                        cached_fx = (_CACHED_LIVE_FEEDS or {}).get("usd_inr")
                    if cached_fx is not None and float(cached_fx) > 0.0:
                        usd_inr = float(cached_fx)
                    else:
                        usd_inr = float(get_db_source_stats(DB_PATH).get("latest_fx_rate", 92.99))

                res = compute_crush_margin(variety, paddy_p, sella_p, golden_p, overrides)
                export_netback = compute_reverse_export_parity(
                    variety,
                    paddy_p,
                    sella_p,
                    golden_p,
                    usd_inr=usd_inr,
                    target_fob_usd_mt=target_fob,
                    port_freight_inr=port_freight,
                    overrides=overrides,
                )
                res["export_netback"] = export_netback
                res["max_safe_paddy_bid_inr"] = export_netback["max_safe_paddy_bid_inr"]
                res["headroom_inr"] = export_netback["headroom_inr"]
            except (TypeError, ValueError) as exc:
                self._send_json({"error": f"Invalid crush simulation parameter: {exc}"}, status=400)
                return
            self._send_json(res)
            return

        if path == "/api/ingest-whatsapp":
            raw_val = data.get("text")
            if not isinstance(raw_val, str) or not raw_val.strip():
                self._send_json({"error": "Please paste non-empty WhatsApp market text to ingest."}, status=400)
                return
            try:
                moisture, bardana, target_fob, freight_port = _parse_arb_fob_params(qs, data)
            except (TypeError, ValueError) as exc:
                self._send_json({"error": f"Invalid arbitrage/FOB parameter: {exc}"}, status=400)
                return
            raw_text = raw_val.strip()
            try:
                summary = ingest_live_whatsapp_text(raw_text, DB_PATH)
            except ValueError as exc:
                self._send_json({"error": f"Invalid WhatsApp dispatch date/content: {exc}"}, status=400)
                return
            has_new = bool(
                summary["paddy_extracted"] > 0
                or summary["rice_extracted"] > 0
                or summary["events_extracted"] > 0
            )
            if has_new:
                db_stats = get_db_source_stats(DB_PATH)
                with _CACHE_LOCK:
                    if _CACHED_LIVE_FEEDS is not None:
                        sources = _CACHED_LIVE_FEEDS.setdefault("sources", {})
                        wa_meta = sources.setdefault("whatsapp_local", {})
                        wa_meta["status"] = "live"
                        wa_meta["synced_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        wa_meta["as_of_date"] = db_stats["latest_whatsapp_date"]
                        wa_meta["detail"] = (
                            f"SQLite WhatsApp/broker corpus ({db_stats['whatsapp_quote_count']} quotes; "
                            f"{db_stats['live_drop_count']} live drops)"
                        )
                        wa_meta["error"] = None
                        wa_meta["records_count"] = db_stats["whatsapp_quote_count"]
            cluster = str(data.get("cluster") or qs.get("cluster", ["aligarh"])[0] or "aligarh").strip().lower()
            selected_variety = _optional_variety(
                data.get("active_variety") or data.get("variety") or qs.get("variety", [""])[0]
            )
            post_ingest_epoch = get_db_epoch()
            snap = get_cached_snapshot(
                cluster=cluster,
                force_retrain=has_new,
                moisture=moisture,
                bardana=bardana,
                target_fob=target_fob,
                freight_port=freight_port,
                selected_variety=selected_variety,
                min_db_epoch=post_ingest_epoch,
            )
            self._send_json({"ingestion": summary, "snapshot": snap})
            return

        if path == "/api/ingest-whatsapp-image":
            raw_imgs = data.get("images")
            if not isinstance(raw_imgs, list) or not raw_imgs:
                self._send_json({"error": "Please upload or paste at least one WhatsApp screenshot image."}, status=400)
                return
            if len(raw_imgs) > 10:
                self._send_json({"error": "Maximum 10 screenshots allowed per upload."}, status=400)
                return
            try:
                moisture, bardana, target_fob, freight_port = _parse_arb_fob_params(qs, data)
                decoded_imgs = [
                    decode_base64_image(img_s)
                    for img_s in raw_imgs
                    if isinstance(img_s, str) and img_s.strip()
                ]
                if not decoded_imgs:
                    raise ValueError("No valid base64 screenshot payloads received")
                ocr_text = ocr_whatsapp_images(decoded_imgs)
                if not ocr_text.strip():
                    raise ValueError("Could not read text from screenshot(s); please try a clearer image")
                summary = ingest_live_whatsapp_text(ocr_text, DB_PATH)
            except (TypeError, ValueError, RuntimeError) as exc:
                self._send_json({"error": f"Screenshot OCR ingestion error: {exc}"}, status=400)
                return

            has_new = bool(
                summary["paddy_extracted"] > 0
                or summary["rice_extracted"] > 0
                or summary["events_extracted"] > 0
            )
            if has_new:
                db_stats = get_db_source_stats(DB_PATH)
                with _CACHE_LOCK:
                    if _CACHED_LIVE_FEEDS is not None:
                        sources = _CACHED_LIVE_FEEDS.setdefault("sources", {})
                        wa_meta = sources.setdefault("whatsapp_local", {})
                        wa_meta["status"] = "live"
                        wa_meta["synced_at"] = dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
                        wa_meta["as_of_date"] = db_stats["latest_whatsapp_date"]
                        wa_meta["detail"] = (
                            f"SQLite WhatsApp/broker corpus ({db_stats['whatsapp_quote_count']} quotes; "
                            f"{db_stats['live_drop_count']} live drops)"
                        )
                        wa_meta["error"] = None
                        wa_meta["records_count"] = db_stats["whatsapp_quote_count"]
            cluster = str(data.get("cluster") or qs.get("cluster", ["aligarh"])[0] or "aligarh").strip().lower()
            selected_variety = _optional_variety(
                data.get("active_variety") or data.get("variety") or qs.get("variety", [""])[0]
            )
            snap = get_cached_snapshot(
                cluster=cluster,
                force_retrain=has_new,
                moisture=moisture,
                bardana=bardana,
                target_fob=target_fob,
                freight_port=freight_port,
                selected_variety=selected_variety,
            )
            self._send_json({"ocr_text": ocr_text, "ingestion": summary, "snapshot": snap})
            return

        if path == "/api/sync-live":
            try:
                moisture, bardana, target_fob, freight_port = _parse_arb_fob_params(qs, data)
            except (TypeError, ValueError) as exc:
                self._send_json({"error": f"Invalid arbitrage/FOB parameter: {exc}"}, status=400)
                return
            feeds, persist_stats = _perform_live_sync(timeout_sec=4.0, refresh_mode="manual")
            cluster = str(data.get("cluster") or qs.get("cluster", ["aligarh"])[0] or "aligarh").strip().lower()
            selected_variety = _optional_variety(
                data.get("active_variety") or data.get("variety") or qs.get("variety", [""])[0]
            )
            force_explicit = bool(data.get("force"))
            force_retrain = bool(persist_stats["data_changed"] or force_explicit)
            post_sync_epoch = get_db_epoch()
            snap = get_cached_snapshot(
                cluster=cluster,
                force_retrain=force_retrain,
                live_feeds_override=feeds,
                moisture=moisture,
                bardana=bardana,
                target_fob=target_fob,
                freight_port=freight_port,
                selected_variety=selected_variety,
                min_db_epoch=(None if force_explicit else post_sync_epoch),
            )
            self._send_json({
                "live_feeds": snap["live_feeds"],
                "persistence": persist_stats,
                "retrained": force_retrain,
                "snapshot": snap,
            })
            return

        if path == "/api/lots":
            try:
                moisture, bardana, target_fob, freight_port = _parse_arb_fob_params(qs, data)
                if "lot_code" in data and data["lot_code"] is not None:
                    if not isinstance(data["lot_code"], str) or not data["lot_code"].strip():
                        raise ValueError("lot_code must be a non-empty string")
                    lot_code = data["lot_code"].strip()
                else:
                    lot_code = f"LOT-{dt.datetime.now().strftime('%H%M%S')}"

                variety = str(data.get("variety", "1718")).strip()
                if variety not in VALID_VARIETIES:
                    raise ValueError(f"variety must be one of {VALID_VARIETIES}")

                asset_type = str(data.get("asset_type", "paddy_combine")).strip()
                if asset_type not in VALID_ASSET_TYPES:
                    raise ValueError(f"asset_type must be one of {VALID_ASSET_TYPES}")

                mandi_origin = str(data.get("mandi_origin", "Khair Mandi (UP)")).strip() or "Khair Mandi (UP)"
                qty_raw = _parse_finite_float(data.get("quantity_qtl"), 1000.0, "quantity_qtl", None, 10_000_000.0)
                qty = max(10.0, qty_raw)
                buy_p_raw = _parse_finite_float(data.get("buy_price_qtl"), 4450.0, "buy_price_qtl", None, 1_000_000.0)
                buy_p = max(1000.0, buy_p_raw)
                raw_buy_date = str(data.get("buy_date") or "").strip()
                if not raw_buy_date:
                    buy_date = dt.date.today().isoformat()
                else:
                    try:
                        buy_date = dt.date.fromisoformat(raw_buy_date).isoformat()
                    except ValueError:
                        # Preserve E2E BVA contract (test_t2_08 sends "not-a-date" expecting days_held >= 1)
                        # without storing unparseable strings in SQLite.
                        buy_date = (dt.date.today() - dt.timedelta(days=15)).isoformat()
                moist = _parse_finite_float(data.get("moisture_pct"), 15.5, "moisture_pct", 0.0, 45.0)
                notes = str(data.get("notes", "")).strip()
            except (TypeError, ValueError) as exc:
                self._send_json({"error": f"Invalid lot parameter: {exc}"}, status=400)
                return

            with DB_WRITE_LOCK:
                conn = get_connection(DB_PATH)
                try:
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
                finally:
                    conn.close()
                sync_cloud_state_if_enabled(DB_PATH)
            cluster = str(data.get("cluster") or qs.get("cluster", ["aligarh"])[0] or "aligarh").strip().lower()
            selected_variety = _optional_variety(
                data.get("active_variety") or data.get("variety") or qs.get("variety", [""])[0]
            )
            snap = get_cached_snapshot(
                cluster=cluster,
                force_retrain=False,
                moisture=moisture,
                bardana=bardana,
                target_fob=target_fob,
                freight_port=freight_port,
                selected_variety=selected_variety,
            )
            self._send_json({
                "ok": True,
                "inventory_lots": snap["inventory_lots"],
                "morning_brief": snap["morning_brief"],
                "morning_brief_by_variety": snap["morning_brief_by_variety"],
                "export_netback_by_variety": {
                    v: snap["varieties"][v]["export_netback"] for v in VALID_VARIETIES
                },
            })
            return

        self._send_json({"error": "Unknown endpoint"}, status=404)

    def do_DELETE(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        qs = urllib.parse.parse_qs(parsed.query)
        if parsed.path.startswith("/api/lots/"):
            try:
                lot_id = int(parsed.path.rsplit("/", 1)[-1])
            except ValueError:
                self._send_json({"error": "Invalid lot id"}, status=400)
                return
            try:
                moisture, bardana, target_fob, freight_port = _parse_arb_fob_params(qs, None)
            except (TypeError, ValueError) as exc:
                self._send_json({"error": f"Invalid arbitrage/FOB parameter: {exc}"}, status=400)
                return
            with DB_WRITE_LOCK:
                conn = get_connection(DB_PATH)
                try:
                    conn.execute("DELETE FROM inventory_lots WHERE id = ?", (lot_id,))
                    conn.commit()
                finally:
                    conn.close()
                sync_cloud_state_if_enabled(DB_PATH)
            cluster = (qs.get("cluster", ["aligarh"])[0] or "aligarh").strip().lower()
            selected_variety = _optional_variety(
                qs.get("active_variety", [""])[0] or qs.get("variety", [""])[0]
            )
            snap = get_cached_snapshot(
                cluster=cluster,
                force_retrain=False,
                moisture=moisture,
                bardana=bardana,
                target_fob=target_fob,
                freight_port=freight_port,
                selected_variety=selected_variety,
            )
            self._send_json({
                "ok": True,
                "inventory_lots": snap["inventory_lots"],
                "morning_brief": snap["morning_brief"],
                "morning_brief_by_variety": snap["morning_brief_by_variety"],
                "export_netback_by_variety": {
                    v: snap["varieties"][v]["export_netback"] for v in VALID_VARIETIES
                },
            })
            return
        self._send_json({"error": "Not found"}, status=404)


def run_server(host: Optional[str] = None, port: Optional[int] = None) -> None:
    bind_host = host or os.environ.get("HOST", "0.0.0.0")
    bind_port = port or int(os.environ.get("PORT", "8080"))

    rebuild_database(force=False, db_path=DB_PATH)
    httpd = ThreadingHTTPServer((bind_host, bind_port), BasmatiRequestHandler)
    print(f"Basmati Intelligence Server listening on http://{bind_host}:{bind_port}", flush=True)

    # Warm live feeds & ML forecast cache asynchronously right after socket bind so Cloud Run startup probe passes in <50ms
    def _warmup() -> None:
        feeds, _ = _perform_live_sync(timeout_sec=2.0, refresh_mode="startup")
        get_cached_snapshot("aligarh", force_retrain=True, live_feeds_override=feeds)

    threading.Thread(target=_warmup, daemon=True).start()

    httpd.serve_forever()


if __name__ == "__main__":
    import sys
    cli_port = int(sys.argv[1]) if len(sys.argv) > 1 else None
    run_server(port=cli_port)
