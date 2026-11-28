"""
Resilient Pure-Stdlib Multi-Tier Live & Historical Data Connectors
for Western UP Basmati Paddy & Rice Intelligence.

Supports:
  - Pure-stdlib SSL CA resolution (certifi optional, system CA bundles, valid SSL_CERT_FILE; NEVER CERT_NONE)
  - Tier 1 FX: open.er-api.com (live) + api.frankfurter.app (historical 2023-present & fallback)
  - Tier 1 Weather: Open-Meteo forecast (+past_days=5) + ERA5 archive (capped at today-5d)
  - Tier 2 Public Mandi: api.data.gov.in (optional DATA_GOV_API_KEY) + CommodityOnline UP HTML / NCDEX spot fallback
  - Tier 3 SNTC Live Prices: structured HTML parser (only marks live when >=1 quote extracted)
  - Concurrent bounded sync_all_live_sources() with strict per-source provenance
"""

from __future__ import annotations

import concurrent.futures
import datetime as dt
import html as html_lib
import json
import math
import os
import re
import ssl
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional, Tuple

from .parser import match_mandi

ALIGARH_LAT = 27.8974
ALIGARH_LON = 78.0880

SYSTEM_CA_CANDIDATES = (
    "/etc/ssl/cert.pem",
    "/etc/ssl/certs/ca-certificates.crt",
    "/etc/pki/tls/certs/ca-bundle.crt",
)

DEFAULT_HEADERS = {
    "User-Agent": "Mozilla/5.0 (compatible; DhanyaQuantUP/2.0; +https://github.com/ausanyal/RicePaddyPricePredictor)",
    "Accept": "application/json,text/html,application/xhtml+xml;q=0.9,*/*;q=0.8",
}

DEFAULT_SNTC_BENCHMARKS: Dict[str, Dict[str, float]] = {
    "1509": {"SELLA": 8575.0, "GOLDEN_SELLA": 9425.0, "STEAM": 9175.0, "OPEN_SELLA": 8000.0, "OPEN_GOLDEN": 8250.0},
    "1718": {"SELLA": 8925.0, "GOLDEN_SELLA": 9675.0, "STEAM": 9725.0, "OPEN_SELLA": 9050.0, "OPEN_GOLDEN": 9850.0},
    "1121": {"SELLA": 9575.0, "GOLDEN_SELLA": 10525.0, "STEAM": 10925.0, "OPEN_SELLA": 9700.0, "OPEN_GOLDEN": 10600.0},
}


def _utc_now_iso() -> str:
    return dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _ist_today() -> dt.date:
    ist = dt.timezone(dt.timedelta(hours=5, minutes=30))
    return dt.datetime.now(ist).date()


def build_ssl_contexts() -> List[ssl.SSLContext]:
    """
    Build ordered list of strict TLS-verifying SSLContext objects (CERT_REQUIRED).
    Ignores missing/broken SSL_CERT_FILE paths and retries across certifi + OS CA bundles
    so both macOS Python without certifi, sandboxed exebox CA overrides, and Debian containers work.
    """
    ca_paths: List[str] = []

    try:
        import certifi  # type: ignore
        cpath = certifi.where()
        if cpath and os.path.isfile(cpath):
            ca_paths.append(cpath)
    except Exception:
        pass

    for candidate in SYSTEM_CA_CANDIDATES:
        if os.path.isfile(candidate) and candidate not in ca_paths:
            ca_paths.append(candidate)

    env_ca = (os.environ.get("SSL_CERT_FILE") or "").strip()
    if env_ca and os.path.isfile(env_ca) and env_ca not in ca_paths:
        ca_paths.append(env_ca)

    contexts: List[ssl.SSLContext] = []
    for p in ca_paths:
        try:
            ctx = ssl.create_default_context(cafile=p)
            ctx.verify_mode = ssl.CERT_REQUIRED
            contexts.append(ctx)
        except Exception:
            continue

    if not contexts:
        ctx = ssl.create_default_context()
        ctx.verify_mode = ssl.CERT_REQUIRED
        contexts.append(ctx)

    return contexts


def build_ssl_context() -> ssl.SSLContext:
    """Primary strict SSLContext (CERT_REQUIRED), ignoring nonexistent SSL_CERT_FILE."""
    return build_ssl_contexts()[0]


def _is_ssl_error(exc: BaseException) -> bool:
    if isinstance(exc, ssl.SSLError):
        return True
    if isinstance(exc, urllib.error.URLError) and isinstance(getattr(exc, "reason", None), ssl.SSLError):
        return True
    msg = str(exc).lower()
    return "certificate verify failed" in msg or "ssl" in msg


def http_get_text(
    url: str,
    timeout_sec: float = 3.0,
    headers: Optional[Dict[str, str]] = None,
) -> str:
    """
    Execute HTTPS/HTTP GET using pure-stdlib urllib with strict TLS verification,
    automatically trying available CA bundle contexts on SSLError.
    """
    req_headers = dict(DEFAULT_HEADERS)
    if headers:
        req_headers.update(headers)
    req = urllib.request.Request(url, headers=req_headers)

    contexts = build_ssl_contexts()
    last_exc: Optional[BaseException] = None
    for idx, ctx in enumerate(contexts):
        try:
            with urllib.request.urlopen(req, timeout=timeout_sec, context=ctx) as resp:
                raw = resp.read()
                charset = "utf-8"
                ctype = resp.headers.get("Content-Type", "")
                m = re.search(r"charset=([A-Za-z0-9_\-]+)", ctype, re.I)
                if m:
                    charset = m.group(1)
                try:
                    return raw.decode(charset, errors="replace")
                except LookupError:
                    return raw.decode("utf-8", errors="replace")
        except Exception as exc:
            last_exc = exc
            if _is_ssl_error(exc) and idx + 1 < len(contexts):
                continue
            raise
    if last_exc is not None:
        raise last_exc
    raise RuntimeError(f"Failed to fetch {url}")


def make_source_meta(
    status: str,
    synced_at: str,
    as_of_date: str,
    detail: str,
    error: Optional[str] = None,
    records_count: int = 0,
) -> Dict[str, Any]:
    return {
        "status": status,
        "synced_at": synced_at,
        "as_of_date": as_of_date,
        "detail": detail,
        "error": error,
        "records_count": int(records_count),
    }


def _parse_valid_fx(raw_val: Any) -> Optional[float]:
    if raw_val is None or isinstance(raw_val, bool):
        return None
    try:
        val = float(raw_val)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val) or not (20.0 <= val <= 250.0):
        return None
    return round(val, 3)


def fetch_live_fx(
    timeout_sec: float = 2.5,
    fallback_fx: float = 92.99,
    fallback_date: str = "2026-11-27",
) -> Dict[str, Any]:
    synced_at = _utc_now_iso()
    errors: List[str] = []

    # Primary: open.er-api.com
    try:
        raw = http_get_text("https://open.er-api.com/v6/latest/USD", timeout_sec=timeout_sec)
        data = json.loads(raw)
        fx_val = _parse_valid_fx((data.get("rates") or {}).get("INR"))
        if fx_val is not None:
            unix_ts = data.get("time_last_update_unix")
            if unix_ts:
                as_of = dt.datetime.fromtimestamp(int(unix_ts), tz=dt.timezone.utc).date().isoformat()
            else:
                as_of = _ist_today().isoformat()
            return {
                "usd_inr": fx_val,
                "as_of_date": as_of,
                "is_live": True,
                "legacy_status": "live_er_api",
                "note": f"Live USD/INR ({fx_val}) from open.er-api.com applied to Mundra FOB parity.",
                "meta": make_source_meta(
                    status="live",
                    synced_at=synced_at,
                    as_of_date=as_of,
                    detail=f"open.er-api.com spot {fx_val} INR/USD",
                    error=None,
                    records_count=1,
                ),
            }
        errors.append("open.er-api.com: missing or invalid rates.INR")
    except Exception as exc:
        errors.append(f"open.er-api.com: {exc}")

    # Secondary: Frankfurter ECB spot
    try:
        raw = http_get_text("https://api.frankfurter.app/latest?from=USD&to=INR", timeout_sec=timeout_sec)
        data = json.loads(raw)
        fx_val = _parse_valid_fx((data.get("rates") or {}).get("INR"))
        if fx_val is not None:
            as_of = str(data.get("date") or _ist_today().isoformat())
            return {
                "usd_inr": fx_val,
                "as_of_date": as_of,
                "is_live": True,
                "legacy_status": "live_frankfurter",
                "note": f"Live ECB USD/INR ({fx_val}) from frankfurter.app applied to Mundra FOB parity.",
                "meta": make_source_meta(
                    status="live",
                    synced_at=synced_at,
                    as_of_date=as_of,
                    detail=f"frankfurter.app ECB spot {fx_val} INR/USD",
                    error=None,
                    records_count=1,
                ),
            }
        errors.append("frankfurter.app: missing or invalid rates.INR")
    except Exception as exc:
        errors.append(f"frankfurter.app: {exc}")

    err_str = "; ".join(errors) if errors else "FX endpoints unreachable"
    return {
        "usd_inr": round(float(fallback_fx), 3),
        "as_of_date": fallback_date,
        "is_live": False,
        "legacy_status": "cached_fallback",
        "note": f"Cached USD/INR {fallback_fx:.2f} (as of {fallback_date}); live FX fallback.",
        "meta": make_source_meta(
            status="cached_fallback",
            synced_at=synced_at,
            as_of_date=fallback_date,
            detail=f"Using cached FX {fallback_fx:.2f} INR/USD",
            error=err_str,
            records_count=1,
        ),
    }


def fetch_historical_fx(
    start_date: str = "2023-01-15",
    end_date: Optional[str] = None,
    timeout_sec: float = 8.0,
) -> Dict[str, float]:
    """
    Fetch historical USD/INR from api.frankfurter.app (ECB reference rates) and
    forward-fill weekends/ECB holidays across every calendar date in [start_date, end_date].
    Returns {} cleanly on network/API failure.
    """
    try:
        start_d = dt.date.fromisoformat(start_date)
        end_d = dt.date.fromisoformat(end_date) if end_date else _ist_today()
        if end_d < start_d:
            return {}

        raw_rates: Dict[str, float] = {}
        cur_start = start_d
        while cur_start <= end_d:
            cur_end = min(end_d, cur_start + dt.timedelta(days=364))
            url = (
                f"https://api.frankfurter.app/{cur_start.isoformat()}..{cur_end.isoformat()}"
                "?from=USD&to=INR"
            )
            payload = json.loads(http_get_text(url, timeout_sec=timeout_sec))
            for d_str, rmap in (payload.get("rates") or {}).items():
                if isinstance(rmap, dict):
                    fx_v = _parse_valid_fx(rmap.get("INR"))
                    if fx_v is not None:
                        raw_rates[str(d_str)] = round(fx_v, 4)
            cur_start = cur_end + dt.timedelta(days=1)

        if not raw_rates:
            return {}

        sorted_dates = sorted(raw_rates.keys())
        last_val = raw_rates[sorted_dates[0]]
        filled: Dict[str, float] = {}
        d = start_d
        while d <= end_d:
            ds = d.isoformat()
            if ds in raw_rates:
                last_val = raw_rates[ds]
            filled[ds] = last_val
            d += dt.timedelta(days=1)
        return filled
    except Exception:
        return {}


def fetch_live_weather(
    timeout_sec: float = 2.5,
    fallback_weather: Optional[Dict[str, Any]] = None,
) -> Dict[str, Any]:
    synced_at = _utc_now_iso()
    today_d = _ist_today()
    today_str = today_d.isoformat()
    base_fallback = dict(
        fallback_weather
        or {
            "location": "Aligarh / Khair / Bulandshahr (Western UP GI Belt)",
            "status": "cached_baseline",
            "temp_max_c": 26.4,
            "temp_min_c": 12.8,
            "rain_next_7d_mm": 0.0,
            "humidity_pct": 54,
            "moisture_advisory": "Dry post-monsoon skies across Western UP; arriving paddy moisture averaging 14.2-15.5% (low driage cut).",
        }
    )

    url = (
        f"https://api.open-meteo.com/v1/forecast?latitude={ALIGARH_LAT}&longitude={ALIGARH_LON}"
        "&daily=temperature_2m_max,temperature_2m_min,precipitation_sum"
        "&current=relative_humidity_2m&timezone=Asia%2FKolkata&past_days=5&forecast_days=7"
    )
    try:
        data = json.loads(http_get_text(url, timeout_sec=timeout_sec))
        daily = data.get("daily") or {}
        times: List[str] = list(daily.get("time") or [])
        tmax_arr = list(daily.get("temperature_2m_max") or [])
        tmin_arr = list(daily.get("temperature_2m_min") or [])
        rain_arr = list(daily.get("precipitation_sum") or [])

        if not times:
            raise ValueError("open-meteo response missing daily.time")

        today_idx = 0
        if today_str in times:
            today_idx = times.index(today_str)
        elif len(times) > 5:
            today_idx = min(5, len(times) - 1)

        fwd_rain = [float(x or 0.0) for x in rain_arr[today_idx : today_idx + 7]]
        rain_7d = round(sum(fwd_rain), 1)
        tmax = round(float(tmax_arr[today_idx] if today_idx < len(tmax_arr) and tmax_arr[today_idx] is not None else 26.4), 1)
        tmin = round(float(tmin_arr[today_idx] if today_idx < len(tmin_arr) and tmin_arr[today_idx] is not None else 12.8), 1)
        hum_val = (data.get("current") or {}).get("relative_humidity_2m")
        hum = int(round(float(hum_val))) if hum_val is not None else 54

        past_daily: Dict[str, Dict[str, float]] = {}
        for i, d_s in enumerate(times):
            if d_s <= today_str:
                past_daily[d_s] = {
                    "temp_max_c": float(tmax_arr[i] or tmax) if i < len(tmax_arr) else tmax,
                    "temp_min_c": float(tmin_arr[i] or tmin) if i < len(tmin_arr) else tmin,
                    "rain_mm": float(rain_arr[i] or 0.0) if i < len(rain_arr) else 0.0,
                    "humidity_pct": float(hum),
                }

        advisory = (
            f"ALERT: {rain_7d} mm rain forecast in Western UP over next 7d — expect 2-3 day mandi arrival dip & higher moisture!"
            if rain_7d >= 5.0
            else f"Clear skies ({rain_7d} mm rain next 7d, {tmax}°C/{tmin}°C) — steady dry paddy arrivals expected."
        )
        weather_obj = {
            "location": "Aligarh / Khair / Bulandshahr (Western UP GI Belt)",
            "status": "live_open_meteo",
            "temp_max_c": tmax,
            "temp_min_c": tmin,
            "rain_next_7d_mm": rain_7d,
            "humidity_pct": hum,
            "moisture_advisory": advisory,
        }
        return {
            "weather": weather_obj,
            "past_daily": past_daily,
            "as_of_date": today_str,
            "is_live": True,
            "meta": make_source_meta(
                status="live",
                synced_at=synced_at,
                as_of_date=today_str,
                detail=f"Open-Meteo Aligarh {tmax}°C/{tmin}°C, {rain_7d}mm/7d",
                error=None,
                records_count=len(times),
            ),
        }
    except Exception as exc:
        base_fallback["status"] = "cached_fallback"
        return {
            "weather": base_fallback,
            "past_daily": {},
            "as_of_date": "2026-11-27",
            "is_live": False,
            "meta": make_source_meta(
                status="cached_fallback",
                synced_at=synced_at,
                as_of_date="2026-11-27",
                detail="Using cached Western UP weather baseline",
                error=f"open-meteo: {exc}",
                records_count=0,
            ),
        }


def fetch_historical_weather(
    start_date: str = "2023-01-15",
    end_date: Optional[str] = None,
    timeout_sec: float = 10.0,
) -> Dict[str, Dict[str, float]]:
    """
    Fetch historical daily Western UP weather from Open-Meteo ERA5 Archive,
    capping archive end_date <= today - 5d (reanalysis lag) and bridging the trailing 5 days
    with forecast?past_days=5. Returns {} cleanly on network failure.
    """
    try:
        start_d = dt.date.fromisoformat(start_date)
        end_d = dt.date.fromisoformat(end_date) if end_date else _ist_today()
        if end_d < start_d:
            return {}

        archive_cap = _ist_today() - dt.timedelta(days=5)
        archive_end = min(end_d, archive_cap)
        result: Dict[str, Dict[str, float]] = {}

        if start_d <= archive_end:
            cur = start_d
            while cur <= archive_end:
                chunk_end = min(archive_end, cur + dt.timedelta(days=364))
                url = (
                    f"https://archive-api.open-meteo.com/v1/archive?latitude={ALIGARH_LAT}&longitude={ALIGARH_LON}"
                    f"&start_date={cur.isoformat()}&end_date={chunk_end.isoformat()}"
                    "&daily=temperature_2m_max,temperature_2m_min,precipitation_sum,relative_humidity_2m_mean"
                    "&timezone=Asia%2FKolkata"
                )
                payload = json.loads(http_get_text(url, timeout_sec=timeout_sec))
                daily = payload.get("daily") or {}
                times = daily.get("time") or []
                tmax_l = daily.get("temperature_2m_max") or []
                tmin_l = daily.get("temperature_2m_min") or []
                rain_l = daily.get("precipitation_sum") or []
                hum_l = daily.get("relative_humidity_2m_mean") or []
                for idx, ds in enumerate(times):
                    if idx < len(tmax_l) and tmax_l[idx] is None:
                        continue
                    result[str(ds)] = {
                        "temp_max_c": round(float(tmax_l[idx] if idx < len(tmax_l) and tmax_l[idx] is not None else 28.0), 1),
                        "temp_min_c": round(float(tmin_l[idx] if idx < len(tmin_l) and tmin_l[idx] is not None else 15.0), 1),
                        "rain_mm": round(float(rain_l[idx] if idx < len(rain_l) and rain_l[idx] is not None else 0.0), 1),
                        "humidity_pct": round(float(hum_l[idx] if idx < len(hum_l) and hum_l[idx] is not None else 58.0), 1),
                    }
                cur = chunk_end + dt.timedelta(days=1)

        if end_d > archive_cap:
            live_w = fetch_live_weather(timeout_sec=min(5.0, timeout_sec))
            for ds, vals in (live_w.get("past_daily") or {}).items():
                if start_date <= ds <= end_d.isoformat() and ds not in result:
                    result[ds] = vals

        return result
    except Exception:
        return {}


def _normalize_iso_date(raw_date: str, default_date: str) -> str:
    s = (raw_date or "").strip()
    for fmt in ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%d %b %Y", "%d-%b-%Y"):
        try:
            return dt.datetime.strptime(s, fmt).date().isoformat()
        except ValueError:
            continue
    return default_date


KISANDEALS_UP_URLS = (
    "https://www.kisandeals.com/mandiprices/PADDY-DHAN-BASMATI/UTTAR-PRADESH/ALL",
    "https://www.kisandeals.com/mandiprices/PADDY-DHAN-BASMATI/UTTAR-PRADESH/BHARTHNA-APMC",
    "https://www.kisandeals.com/mandiprices/PADDY-DHAN-BASMATI/UTTAR-PRADESH/ETAWAH-APMC",
    "https://www.kisandeals.com/mandiprices/PADDY-DHAN-BASMATI/UTTAR-PRADESH/AURAIYA-APMC",
)


def _extract_inr_amount(cell_text: str) -> Optional[float]:
    cleaned = re.sub(r"[₹,\s]", "", cell_text or "")
    m = re.search(r"(-?\d+(?:\.\d+)?)", cleaned)
    if not m:
        return None
    try:
        return float(m.group(1))
    except ValueError:
        return None


def _parse_data_gov_records(records: List[Dict[str, Any]], source_tag: str = "agmarknet_data_gov") -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    today_str = _ist_today().isoformat()
    for rec in records:
        comm = str(rec.get("commodity") or "").upper()
        var_raw = str(rec.get("variety") or "")
        var_up = var_raw.upper().strip()
        combo = f"{comm} {var_up}".upper()
        if "RICE" in combo and "PADDY" not in combo and "DHAN" not in combo:
            continue
        if "PADDY" not in combo and "DHAN" not in combo and "BASMATI" not in combo:
            continue

        market_name = str(rec.get("market") or rec.get("district") or "").strip()
        state_raw = str(rec.get("state") or "").upper()
        matched = match_mandi(f"{market_name} {state_raw}")
        if not matched or matched[0] == "UP_OTHER":
            continue
        mandi_code, mandi_meta = matched

        try:
            p_min = float(rec.get("min_price") or 0)
            p_max = float(rec.get("max_price") or 0)
            p_modal = float(rec.get("modal_price") or 0)
        except (TypeError, ValueError):
            continue
        if p_modal <= 0:
            p_modal = (p_min + p_max) / 2.0 if (p_min > 0 and p_max > 0) else 0.0
        if p_modal < 1500 or p_modal > 7000:
            continue
        if p_min <= 0:
            p_min = p_modal
        if p_max <= 0:
            p_max = p_modal

        m_var = re.search(r"\b(1718|1121|1509)\b", combo)
        is_generic_apmc = False
        if m_var:
            variety = m_var.group(1)
            htype = "COMBINED" if any(k in combo for k in ("COMBINE", "COMBINED", "COM")) else "HATH"
            q_note = "Agmarknet Official APMC Modal"
            eff_source = source_tag
        elif ("PADDY" in comm or "DHAN" in comm) and "SUPERFINE" in var_up and "BASMATI" in var_up:
            if not (3800.0 <= p_modal <= 5500.0):
                continue
            variety = "1718"
            htype = "COMBINED"
            q_note = "Agmarknet Official APMC SuperFine Basmati Modal"
            eff_source = source_tag
        elif ("PADDY" in comm or "DHAN" in comm) and var_up == "BASMATI":
            if not (3650.0 <= p_modal <= 4650.0):
                continue
            variety = "1509"
            htype = "COMBINED"
            q_note = "Agmarknet Official APMC Basmati Modal"
            is_generic_apmc = True
            eff_source = "kisandeals_apmc_generic" if source_tag.startswith("kisandeals") else source_tag
        else:
            continue

        q_date = _normalize_iso_date(str(rec.get("arrival_date") or ""), today_str)
        out.append({
            "quote_date": q_date,
            "mandi_code": mandi_code,
            "mandi_name": mandi_meta["name"],
            "state": mandi_meta["state"],
            "region": mandi_meta["region"],
            "is_western_up": mandi_meta["is_western_up"],
            "variety": variety,
            "harvest_type": htype,
            "crop_age": "NEW",
            "min_price": round(p_min, 1),
            "max_price": round(p_max, 1),
            "modal_price": round(p_modal, 1),
            "price_change": 0.0,
            "arrival_bags": None,
            "quality_note": q_note,
            "source": eff_source if not is_generic_apmc else eff_source,
        })
    return out


def _parse_kisandeals_html(html_text: str) -> List[Dict[str, Any]]:
    """
    Parse structured UP APMC Basmati paddy auction tables from KisanDeals (mirroring official
    UP Mandi Parishad / Agmarknet APMC daily entries, including Bharthna APMC, Etawah APMC,
    Auraiya APMC, Siyana APMC, Ghiraur APMC, etc.).
    """
    out: List[Dict[str, Any]] = []
    today_str = _ist_today().isoformat()
    seen_keys = set()

    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.I | re.S):
        raw_cells = [
            re.sub(r"\s+", " ", html_lib.unescape(re.sub(r"<[^>]+>", " ", c))).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.I | re.S)
        ]
        cells = [c for c in raw_cells if c]
        if len(cells) < 9:
            continue
        comm_col, var_col, market_col, _dist_col, state_col = cells[0], cells[1], cells[2], cells[3], cells[4]
        if comm_col.upper() == "COMMODITY" or var_col.upper() == "VARIETY":
            continue
        comm_up = comm_col.upper()
        if "PADDY" not in comm_up or "BASMATI" not in comm_up:
            continue
        if "UTTAR PRADESH" not in state_col.upper() and state_col.upper() != "UP":
            continue

        matched = match_mandi(f"{market_col} UP")
        if not matched or matched[0] == "UP_OTHER":
            continue
        mandi_code, mandi_meta = matched

        p_min = _extract_inr_amount(cells[5])
        p_modal = _extract_inr_amount(cells[6])
        p_max = _extract_inr_amount(cells[7])
        if p_modal is None or p_modal <= 0:
            continue
        if p_min is None or p_min <= 0:
            p_min = p_modal
        if p_max is None or p_max <= 0:
            p_max = p_modal

        date_cand = ""
        for tail_c in cells[8:]:
            m_d = re.search(r"\b(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}|\d{4}[/\-]\d{1,2}[/\-]\d{1,2})\b", tail_c)
            if m_d:
                date_cand = m_d.group(1)
                break
        q_date = _normalize_iso_date(date_cand, today_str)

        var_up = var_col.upper().strip()
        m_var = re.search(r"\b(1718|1121|1509)\b", var_up)
        if m_var:
            if not (3400.0 <= p_modal <= 6500.0):
                continue
            variety = m_var.group(1)
            q_note = f"Official APMC {var_col} Modal ({market_col})"
            src_tag = "kisandeals_apmc"
        elif "SUPERFINE" in var_up and "BASMATI" in var_up:
            if not (3800.0 <= p_modal <= 5500.0):
                continue
            variety = "1718"
            q_note = f"Official APMC SuperFine Basmati Modal ({market_col})"
            src_tag = "kisandeals_apmc"
        elif var_up == "BASMATI":
            if not (3650.0 <= p_modal <= 4650.0):
                continue
            variety = "1509"
            q_note = f"Official APMC Basmati Modal ({market_col})"
            src_tag = "kisandeals_apmc_generic"
        else:
            continue

        dedup_key = (q_date, mandi_code, variety, round(p_modal, 1))
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        out.append({
            "quote_date": q_date,
            "mandi_code": mandi_code,
            "mandi_name": mandi_meta["name"],
            "state": mandi_meta["state"],
            "region": mandi_meta["region"],
            "is_western_up": mandi_meta["is_western_up"],
            "variety": variety,
            "harvest_type": "COMBINED",
            "crop_age": "NEW",
            "min_price": round(p_min, 1),
            "max_price": round(p_max, 1),
            "modal_price": round(p_modal, 1),
            "price_change": 0.0,
            "arrival_bags": None,
            "quality_note": q_note,
            "source": src_tag,
        })
    return out


def _parse_commodityonline_html(html_text: str) -> List[Dict[str, Any]]:
    out: List[Dict[str, Any]] = []
    today_str = _ist_today().isoformat()
    for row_html in re.findall(r"<tr[^>]*>(.*?)</tr>", html_text, re.I | re.S):
        cells = [
            html_lib.unescape(re.sub(r"<[^>]+>", " ", c)).strip()
            for c in re.findall(r"<t[dh][^>]*>(.*?)</t[dh]>", row_html, re.I | re.S)
        ]
        cells = [re.sub(r"\s+", " ", c) for c in cells if c]
        if len(cells) < 5:
            continue
        row_joined = " | ".join(cells)
        m_var = re.search(r"\b(1718|1121|1509)\b", row_joined)
        if not m_var:
            continue
        variety = m_var.group(1)
        matched = None
        for cell in cells[:3]:
            matched = match_mandi(f"{cell} UP")
            if matched:
                break
        if not matched:
            continue
        mandi_code, mandi_meta = matched

        nums: List[float] = []
        date_cand = ""
        for cell in cells:
            m_date = re.search(r"\b(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}|\d{4}[/\-]\d{1,2}[/\-]\d{1,2})\b", cell)
            if m_date:
                date_cand = m_date.group(1)
            cleaned_cell = re.sub(r"\b(\d{1,2}[/\-]\d{1,2}[/\-]\d{2,4}|\d{4}[/\-]\d{1,2}[/\-]\d{1,2})\b", " ", cell)
            cleaned_cell = re.sub(r"\b(1718|1121|1509|1401|1847|1885|202\d|203\d)\b", " ", cleaned_cell)
            for num_s in re.findall(r"\b([2-7],?\d{3}(?:\.\d+)?)\b", cleaned_cell):
                val = float(num_s.replace(",", ""))
                if 2000 <= val <= 8500:
                    nums.append(val)
        if not nums:
            continue
        p_min = min(nums)
        p_max = max(nums)
        p_modal = nums[-1] if len(nums) >= 3 else round((p_min + p_max) / 2.0, 1)
        out.append({
            "quote_date": _normalize_iso_date(date_cand, today_str),
            "mandi_code": mandi_code,
            "mandi_name": mandi_meta["name"],
            "state": mandi_meta["state"],
            "region": mandi_meta["region"],
            "is_western_up": mandi_meta["is_western_up"],
            "variety": variety,
            "harvest_type": "HATH",
            "crop_age": "NEW",
            "min_price": round(p_min, 1),
            "max_price": round(p_max, 1),
            "modal_price": round(p_modal, 1),
            "price_change": 0.0,
            "arrival_bags": None,
            "quality_note": "CommodityOnline UP Public Spot",
            "source": "commodityonline_up",
        })
    return out


def fetch_live_mandi_public(timeout_sec: float = 3.5) -> Dict[str, Any]:
    """
    Fetch live public UP Basmati paddy mandi quotes:
      Tier A: api.data.gov.in Agmarknet daily resource (9ef84268-...) if DATA_GOV_API_KEY is set.
      Tier B: Public CommodityOnline UP Basmati HTML table fallback if reachable without key.
    """
    synced_at = _utc_now_iso()
    api_key = (os.environ.get("DATA_GOV_API_KEY") or "").strip()
    errors: List[str] = []
    quotes: List[Dict[str, Any]] = []

    if api_key:
        try:
            params = urllib.parse.urlencode({
                "api-key": api_key,
                "format": "json",
                "filters[state]": "Uttar Pradesh",
                "limit": "250",
            })
            url = f"https://api.data.gov.in/resource/9ef84268-d588-465a-a308-a864a43d0070?{params}"
            data = json.loads(http_get_text(url, timeout_sec=timeout_sec))
            quotes = _parse_data_gov_records(list(data.get("records") or []), source_tag="agmarknet_data_gov")
            if not quotes:
                params_b = urllib.parse.urlencode({
                    "api-key": api_key,
                    "format": "json",
                    "filters[state]": "Uttar Pradesh",
                    "filters[commodity]": "Paddy(Dhan)(Basmati)",
                    "limit": "250",
                })
                url_b = f"https://api.data.gov.in/resource/9ef84268-d588-465a-a308-a864a43d0070?{params_b}"
                data_b = json.loads(http_get_text(url_b, timeout_sec=timeout_sec))
                quotes = _parse_data_gov_records(list(data_b.get("records") or []), source_tag="agmarknet_data_gov")
            if quotes:
                latest_d = max(q["quote_date"] for q in quotes)
                return {
                    "quotes": quotes,
                    "is_live": True,
                    "meta": make_source_meta(
                        status="live",
                        synced_at=synced_at,
                        as_of_date=latest_d,
                        detail=f"data.gov.in Agmarknet: {len(quotes)} UP Basmati quotes",
                        error=None,
                        records_count=len(quotes),
                    ),
                }
            errors.append("data.gov.in: 0 matching UP 1718/1121/1509 records returned")
        except Exception as exc:
            errors.append(f"data.gov.in: {exc}")
    else:
        errors.append("DATA_GOV_API_KEY not set")

    # Tier B: No-key public HTML fallback (CommodityOnline UP Basmati)
    try:
        co_url = "https://www.commodityonline.com/mandiprices/paddy-dhan-basmati/uttar-pradesh"
        co_html = http_get_text(co_url, timeout_sec=min(timeout_sec, 2.5))
        co_quotes = _parse_commodityonline_html(co_html)
        if co_quotes:
            latest_d = max(q["quote_date"] for q in co_quotes)
            return {
                "quotes": co_quotes,
                "is_live": True,
                "meta": make_source_meta(
                    status="live",
                    synced_at=synced_at,
                    as_of_date=latest_d,
                    detail=f"CommodityOnline UP public spot: {len(co_quotes)} quotes",
                    error="; ".join(errors) if errors else None,
                    records_count=len(co_quotes),
                ),
            }
        errors.append("commodityonline.com: 0 structured UP 1718/1121/1509 rows parsed")
    except Exception as exc:
        errors.append(f"commodityonline.com: {exc}")

    # Tier C: No-key public APMC HTML feed (KisanDeals UP + Bharthna / Etawah / Auraiya APMC)
    kd_quotes: List[Dict[str, Any]] = []
    kd_seen = set()

    def _fetch_one_kd(kd_url: str) -> Tuple[str, Optional[str], Optional[str]]:
        try:
            return kd_url, http_get_text(kd_url, timeout_sec=min(timeout_sec, 3.0)), None
        except Exception as kd_exc:
            return kd_url, None, str(kd_exc)

    with concurrent.futures.ThreadPoolExecutor(max_workers=len(KISANDEALS_UP_URLS)) as kd_pool:
        kd_results = list(kd_pool.map(_fetch_one_kd, KISANDEALS_UP_URLS))

    kd_errs: List[str] = []
    for _u, kd_html, kd_err in kd_results:
        if kd_html:
            for q in _parse_kisandeals_html(kd_html):
                dkey = (q["quote_date"], q["mandi_code"], q["variety"], q["modal_price"])
                if dkey not in kd_seen:
                    kd_seen.add(dkey)
                    kd_quotes.append(q)
        elif kd_err:
            kd_errs.append(kd_err)

    if kd_quotes:
        latest_d = max(q["quote_date"] for q in kd_quotes)
        mandi_cnt = len({q["mandi_code"] for q in kd_quotes})
        return {
            "quotes": kd_quotes,
            "is_live": True,
            "meta": make_source_meta(
                status="live",
                synced_at=synced_at,
                as_of_date=latest_d,
                detail=f"UP APMC public spot (KisanDeals/Agmarknet): {len(kd_quotes)} quotes across {mandi_cnt} mandis",
                error=None,
                records_count=len(kd_quotes),
            ),
        }
    if kd_errs:
        errors.append(f"kisandeals.com: {kd_errs[0]}")
    else:
        errors.append("kisandeals.com: 0 UP Basmati APMC rows parsed")

    return {
        "quotes": [],
        "is_live": False,
        "meta": make_source_meta(
            status="unavailable",
            synced_at=synced_at,
            as_of_date="2026-11-27",
            detail="Public mandi API unavailable; using WhatsApp & cached mandi corpus",
            error="; ".join(errors),
            records_count=0,
        ),
    }


def fetch_historical_mandi(
    start_year: int = 2023,
    timeout_sec: float = 12.0,
) -> Dict[str, Dict[str, float]]:
    """
    Fetch historical variety-wise UP Basmati paddy modal prices via data.gov.in (35985678-...)
    when DATA_GOV_API_KEY is available. Returns {date: {variety: modal_price}} or {}.
    """
    api_key = (os.environ.get("DATA_GOV_API_KEY") or "").strip()
    if not api_key:
        return {}
    try:
        by_date_var: Dict[str, Dict[str, List[float]]] = {}
        for offset in range(0, 2000, 500):
            params = urllib.parse.urlencode({
                "api-key": api_key,
                "format": "json",
                "filters[state]": "Uttar Pradesh",
                "filters[commodity]": "Paddy(Dhan)(Basmati)",
                "limit": "500",
                "offset": str(offset),
            })
            url = f"https://api.data.gov.in/resource/35985678-0d79-46b4-9ed6-6f13308a1d24?{params}"
            data = json.loads(http_get_text(url, timeout_sec=timeout_sec))
            recs = list(data.get("records") or [])
            if not recs:
                break
            parsed = _parse_data_gov_records(recs, source_tag="agmarknet_historical")
            for q in parsed:
                ds = q["quote_date"]
                if int(ds[:4]) < start_year:
                    continue
                by_date_var.setdefault(ds, {}).setdefault(q["variety"], []).append(q["modal_price"])
            if len(recs) < 500:
                break

        out: Dict[str, Dict[str, float]] = {}
        for ds, vmap in by_date_var.items():
            out[ds] = {var: round(sum(vals) / len(vals), 1) for var, vals in vmap.items() if vals}
        return out
    except Exception:
        return {}


def _parse_sntc_html(html_text: str) -> Tuple[Dict[str, Dict[str, float]], List[Dict[str, Any]]]:
    """
    Extract genuine structured SNTC rice quotes from HTML tables/rows.
    Requires variety (1718|1121|1509) + grade (GOLDEN SELLA|SELLA|STEAM) + realistic INR/qtl price (5500..14000).
    """
    today_str = _ist_today().isoformat()
    parsed_map: Dict[str, Dict[str, float]] = {}
    rice_quotes: List[Dict[str, Any]] = []

    blocks = re.findall(r"<(?:tr|li|div|p)[^>]*>(.*?)</(?:tr|li|div|p)>", html_text, re.I | re.S)
    if not blocks:
        blocks = html_text.splitlines()

    seen = set()
    for blk in blocks:
        text = html_lib.unescape(re.sub(r"<[^>]+>", " ", blk))
        text = re.sub(r"\s+", " ", text).strip()
        if len(text) < 10 or len(text) > 220:
            continue
        tu = text.upper()
        m_var = re.search(r"\b(1718|1121|1509)\b", tu)
        if not m_var:
            continue
        var = m_var.group(1)
        if "GOLDEN" in tu and ("SELLA" in tu or "SELA" in tu):
            grade = "GOLDEN_SELLA"
        elif "SELLA" in tu or "SELA" in tu:
            grade = "SELLA"
        elif "STEAM" in tu:
            grade = "STEAM"
        else:
            continue

        cleaned = re.sub(r"(?<=\d),(?=\d{3}\b)", "", tu)
        cleaned = re.sub(r"\b(1718|1121|1509|202\d|203\d)\b", " ", cleaned)
        m_rng = re.search(r"(?:₹|RS\.?|INR)?\s*(\d{4,5})\s*[-–]\s*(?:₹|RS\.?|INR)?\s*(\d{4,5})", cleaned)
        if m_rng:
            p_min = float(m_rng.group(1))
            p_max = float(m_rng.group(2))
        else:
            nums = [float(x) for x in re.findall(r"\b([5-9]\d{3}|1[0-4]\d{3})\b", cleaned)]
            if not nums:
                continue
            p_min = min(nums)
            p_max = max(nums)

        if not (5500.0 <= p_min <= 14000.0 and 5500.0 <= p_max <= 14000.0) or p_max - p_min > 1500.0:
            continue
        if (var, grade) in seen:
            continue
        seen.add((var, grade))
        p_mid = round((p_min + p_max) / 2.0, 1)
        parsed_map.setdefault(var, {})[grade] = p_mid
        rice_quotes.append({
            "quote_date": today_str,
            "origin_region": "Haryana / Delhi Line",
            "destination": "Ex-Mill SNTC Live",
            "variety": var,
            "grade": grade,
            "crop_age": "NEW",
            "min_price": p_min,
            "max_price": p_max,
            "mid_price": p_mid,
            "kett_whiteness": None,
            "buyer_names": "SNTC Portal Benchmark",
            "tonnage_mt": None,
            "is_confirmed_deal": 0,
            "sentiment_score": 0.0,
            "source": "sntc_live",
        })

    return parsed_map, rice_quotes


def fetch_live_sntc(
    timeout_sec: float = 3.0,
    fallback_benchmarks: Optional[Dict[str, Dict[str, float]]] = None,
    fallback_date: str = "2026-11-27",
) -> Dict[str, Any]:
    synced_at = _utc_now_iso()
    benchmarks = {k: dict(v) for k, v in (fallback_benchmarks or DEFAULT_SNTC_BENCHMARKS).items()}
    today_str = _ist_today().isoformat()

    try:
        html_text = http_get_text("https://sntcgroup.com/live-prices", timeout_sec=timeout_sec)
        parsed_map, rice_quotes = _parse_sntc_html(html_text)
        if rice_quotes:
            for var, gmap in parsed_map.items():
                benchmarks.setdefault(var, {}).update(gmap)
            return {
                "benchmarks": benchmarks,
                "quotes": rice_quotes,
                "as_of_date": today_str,
                "is_live": True,
                "legacy_status": "live_sntc_scraped",
                "meta": make_source_meta(
                    status="live",
                    synced_at=synced_at,
                    as_of_date=today_str,
                    detail=f"SNTC live HTML: {len(rice_quotes)} structured ex-mill quotes",
                    error=None,
                    records_count=len(rice_quotes),
                ),
            }
        err_msg = "Granular SNTC price tables require registration/login; 0 public quotes extracted"
    except Exception as exc:
        err_msg = f"sntcgroup.com: {exc}"

    return {
        "benchmarks": benchmarks,
        "quotes": [],
        "as_of_date": fallback_date,
        "is_live": False,
        "legacy_status": "cached_snapshot",
        "meta": make_source_meta(
            status="cached_fallback",
            synced_at=synced_at,
            as_of_date=fallback_date,
            detail="Using cached SNTC benchmark snapshot",
            error=err_msg,
            records_count=len(benchmarks),
        ),
    }


def sync_all_live_sources(
    timeout_sec: float = 2.5,
    refresh_mode: str = "manual",
    db_stats: Optional[Dict[str, Any]] = None,
    fallback_fx: float = 92.99,
    fallback_fx_date: str = "2026-11-27",
    fallback_sntc: Optional[Dict[str, Dict[str, float]]] = None,
) -> Dict[str, Any]:
    """
    Execute FX, Open-Meteo Weather, Public Mandi, and SNTC fetchers concurrently
    with bounded timeout and return unified live_feeds + fetched quote payloads.
    """
    synced_at = _utc_now_iso()
    db_info = db_stats or {}

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as pool:
        fut_fx = pool.submit(fetch_live_fx, timeout_sec, fallback_fx, fallback_fx_date)
        fut_weather = pool.submit(fetch_live_weather, timeout_sec)
        fut_mandi = pool.submit(fetch_live_mandi_public, max(timeout_sec, 3.0))
        fut_sntc = pool.submit(fetch_live_sntc, timeout_sec, fallback_sntc, "2026-11-27")

        fx_res = fut_fx.result()
        weather_res = fut_weather.result()
        mandi_res = fut_mandi.result()
        sntc_res = fut_sntc.result()

    wa_date = str(db_info.get("latest_whatsapp_date") or "2026-11-27")
    wa_count = int(db_info.get("whatsapp_quote_count") or 0)
    wa_live_drops = int(db_info.get("live_drop_count") or 0)
    wa_meta = make_source_meta(
        status="live" if wa_live_drops > 0 else "cached_fallback",
        synced_at=synced_at,
        as_of_date=wa_date,
        detail=(
            f"SQLite WhatsApp/broker corpus ({wa_count} quotes; {wa_live_drops} live drops)"
            if wa_count
            else "Seeded WhatsApp broker corpus"
        ),
        error=None,
        records_count=wa_count,
    )

    sources = {
        "fx": fx_res["meta"],
        "weather": weather_res["meta"],
        "mandi_public": mandi_res["meta"],
        "sntc": sntc_res["meta"],
        "whatsapp_local": wa_meta,
    }

    feeds: Dict[str, Any] = {
        "synced_at": synced_at,
        "refresh_mode": refresh_mode,
        "sources": sources,
        "usd_inr": fx_res["usd_inr"],
        "weather_summary": weather_res["weather"],
        "sntc_benchmarks": sntc_res["benchmarks"],
        # Legacy V1 keys preserved for backward compatibility
        "weather": weather_res["weather"],
        "fx": {
            "status": fx_res["legacy_status"],
            "usd_inr": fx_res["usd_inr"],
            "as_of_date": fx_res["as_of_date"],
            "note": fx_res["note"],
        },
        "sntc_live": {
            "status": sntc_res["legacy_status"],
            "quotes_found": len(sntc_res["quotes"]) or len(sntc_res["benchmarks"]),
            "benchmarks": sntc_res["benchmarks"],
        },
    }

    return {
        "feeds": feeds,
        "fetched_paddy_quotes": mandi_res["quotes"],
        "fetched_rice_quotes": sntc_res["quotes"],
        "fx_rate": fx_res["usd_inr"],
        "fx_date": fx_res["as_of_date"],
        "fx_is_live": fx_res["is_live"],
        "weather_date": weather_res["as_of_date"],
        "weather_is_live": weather_res["is_live"],
        "mandi_is_live": mandi_res["is_live"],
        "sntc_is_live": sntc_res["is_live"],
    }
