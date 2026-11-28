"""
SQLite3 Market Lakehouse & Mill Operations Persistence Layer.
"""

from __future__ import annotations

import datetime as dt
import gzip
import hashlib
import json
import os
import sqlite3
import threading
from typing import Any, Dict, List, Optional

from .cloud_state import (
    download_gcs_state,
    get_active_gcs_bucket,
    redact_sensitive_numbers,
    upload_gcs_state,
)
from .historical_scraper import build_continuous_western_up_series, ramadan_restock_impulse
from .parser import parse_whatsapp_corpus

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "basmati_intelligence.db")
CANONICAL_PROD_DB_PATH = DB_PATH
RAW_WHATSAPP_PATH = os.path.join(
    BASE_DIR, "data", "raw", "WhatsApp Chat with INTERNATIONAL SMS (C).txt"
)
SEED_GZ_PATH = os.path.join(BASE_DIR, "data", "seed_market_data.json.gz")
MAX_WHATSAPP_FUTURE_DAYS = 30
MIN_MARKET_DATE = dt.date(2020, 1, 1)
DB_WRITE_LOCK = threading.RLock()
_DB_EPOCH = 1


def get_db_epoch() -> int:
    return _DB_EPOCH


def bump_db_epoch() -> int:
    global _DB_EPOCH
    with DB_WRITE_LOCK:
        _DB_EPOCH += 1
        return _DB_EPOCH


def max_allowed_market_date() -> dt.date:
    return max(dt.date.today(), dt.date(2026, 11, 27)) + dt.timedelta(days=MAX_WHATSAPP_FUTURE_DAYS)


def get_connection(db_path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA busy_timeout=15000;")
    # Use DELETE journal on Cloud Run container overlayfs (where K_SERVICE is set) and WAL locally
    jmode = "DELETE" if os.environ.get("K_SERVICE") else "WAL"
    cur_mode = conn.execute("PRAGMA journal_mode;").fetchone()
    if not cur_mode or str(cur_mode[0]).upper() != jmode:
        with DB_WRITE_LOCK:
            conn.execute(f"PRAGMA journal_mode={jmode};")
    conn.execute("PRAGMA synchronous=NORMAL;")
    return conn


def init_schema(conn: sqlite3.Connection) -> None:
    conn.executescript(
        """
        CREATE TABLE IF NOT EXISTS paddy_quotes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quote_date TEXT NOT NULL,
            mandi_code TEXT NOT NULL,
            mandi_name TEXT NOT NULL,
            state TEXT NOT NULL,
            region TEXT NOT NULL,
            is_western_up INTEGER NOT NULL,
            variety TEXT NOT NULL,
            harvest_type TEXT NOT NULL,
            crop_age TEXT NOT NULL,
            min_price REAL NOT NULL,
            max_price REAL NOT NULL,
            modal_price REAL NOT NULL,
            price_change REAL DEFAULT 0,
            arrival_bags INTEGER,
            quality_note TEXT,
            source TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_paddy_date_var ON paddy_quotes(quote_date, variety, is_western_up);

        CREATE TABLE IF NOT EXISTS rice_quotes (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            quote_date TEXT NOT NULL,
            origin_region TEXT NOT NULL,
            destination TEXT NOT NULL,
            variety TEXT NOT NULL,
            grade TEXT NOT NULL,
            crop_age TEXT NOT NULL,
            min_price REAL NOT NULL,
            max_price REAL NOT NULL,
            mid_price REAL NOT NULL,
            kett_whiteness INTEGER,
            buyer_names TEXT,
            tonnage_mt INTEGER,
            is_confirmed_deal INTEGER DEFAULT 0,
            sentiment_score REAL DEFAULT 0,
            source TEXT NOT NULL
        );

        CREATE INDEX IF NOT EXISTS idx_rice_date_var ON rice_quotes(quote_date, variety, grade);

        CREATE TABLE IF NOT EXISTS daily_master_series (
            series_date TEXT NOT NULL,
            variety TEXT NOT NULL,
            paddy_combine_up REAL NOT NULL,
            paddy_combine_bellwether REAL NOT NULL,
            rice_sella_up REAL NOT NULL,
            rice_golden_sella_up REAL NOT NULL,
            up_arrival_bags INTEGER NOT NULL,
            exporter_deals INTEGER NOT NULL,
            sentiment_index REAL NOT NULL,
            usd_inr REAL NOT NULL,
            ramadan_impulse REAL NOT NULL,
            data_source TEXT NOT NULL,
            regime_note TEXT,
            PRIMARY KEY (series_date, variety)
        );

        CREATE TABLE IF NOT EXISTS market_events (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            event_date TEXT NOT NULL,
            category TEXT NOT NULL,
            headline TEXT NOT NULL,
            fx_rate REAL,
            sentiment REAL DEFAULT 0,
            raw_excerpt TEXT
        );

        CREATE TABLE IF NOT EXISTS inventory_lots (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            created_at TEXT NOT NULL,
            lot_code TEXT NOT NULL,
            variety TEXT NOT NULL,
            asset_type TEXT NOT NULL,
            mandi_origin TEXT NOT NULL,
            quantity_qtl REAL NOT NULL,
            buy_price_qtl REAL NOT NULL,
            buy_date TEXT NOT NULL,
            moisture_pct REAL DEFAULT 15.0,
            notes TEXT
        );

        CREATE TABLE IF NOT EXISTS ingested_messages (
            content_hash TEXT PRIMARY KEY,
            ingested_at TEXT NOT NULL,
            source TEXT NOT NULL,
            paddy_count INTEGER NOT NULL DEFAULT 0,
            rice_count INTEGER NOT NULL DEFAULT 0,
            event_count INTEGER NOT NULL DEFAULT 0,
            raw_text TEXT
        );
        """
    )
    cols = {r["name"] for r in conn.execute("PRAGMA table_info(ingested_messages)").fetchall()}
    if "raw_text" not in cols:
        conn.execute("ALTER TABLE ingested_messages ADD COLUMN raw_text TEXT;")
    conn.commit()


SEEDED_REGIME_EVENTS = [
    ("2023-08-27", "DGFT_POLICY", "India imposes $1,200/MT Minimum Export Price (MEP) on Basmati & 20% parboiled export duty", None, -0.65, "DGFT notification temporarily stalls medium-grade Sella contracts pending floor revision to $950/MT."),
    ("2024-09-14", "DGFT_POLICY", "Government of India abolishes $950/MT Basmati MEP — restoring full export pricing freedom", None, 0.85, "APEDA removes $950/MT floor, unleashing strong 1509 & 1718 Sella demand from Iraq, UAE, Saudi Arabia & Yemen."),
    ("2026-09-25", "AIREA_ADVISORY", "AIREA President Advisory: Avoid Panic Buying Amid Good Kharif 2026 Crop Indications", None, -0.35, "All India Rice Exporters Association advises members to avoid panic buying during early Kharif arrivals."),
    ("2026-10-28", "SNTC_INTEL", "UP Paddy Prices Rise on Aggressive Buying by Haryana & Punjab Millers", None, 0.65, "Outside millers from Karnal/Taraori actively lifting 1509 & 1718 combine lots from Western UP mandis."),
    ("2026-11-02", "EXPORT_FOB", "1509 Basmati Export Deal Reported at $1,050/MT FOB Mundra Amid Vessel Rush", None, 0.70, "Immediate panic buying supported by vessel availability at Mundra & strong miller holding capacity."),
    ("2026-11-12", "UP_STOCK_HOLDING", "Western UP Millers Holding Substantial Basmati Stock Anticipating Higher Winter Realizations", None, 0.45, "Limited selling pressure from UP mills; market watching upcoming pre-Ramadan & Iran restocking demand."),
    ("2026-11-26", "IREF_POLICY", "IREF Bulletin: No Immediate Export Ban Likely on Non-Basmati Rice — Relief for Exporters", None, 0.40, "Indian Rice Exporters Federation confirms export shipments continue normally without new restrictions."),
    ("2026-11-27", "FX_INR_USD", "Rupee Weakens to 92.99/USD Close — Boosting Basmati Exporter INR Realization", 92.99, 0.50, "INR closed 0.6% lower at 92.99 against USD, adding ~₹55-75/qtl export netback cushion for Sella exporters."),
]


def rebuild_database(force: bool = False, db_path: str = DB_PATH) -> Dict[str, int]:
    with DB_WRITE_LOCK:
        return _rebuild_database_unlocked(force=force, db_path=db_path)


def _rebuild_database_unlocked(force: bool = False, db_path: str = DB_PATH) -> Dict[str, int]:
    conn = get_connection(db_path)
    init_schema(conn)

    existing = conn.execute("SELECT COUNT(*) AS c FROM daily_master_series").fetchone()["c"]
    if existing > 0 and not force:
        conn.close()
        restored = restore_cloud_state_if_enabled(db_path=db_path)
        conn2 = get_connection(db_path)
        try:
            paddy_c = conn2.execute("SELECT COUNT(*) AS c FROM paddy_quotes").fetchone()["c"]
            rice_c = conn2.execute("SELECT COUNT(*) AS c FROM rice_quotes").fetchone()["c"]
            master_c = conn2.execute("SELECT COUNT(*) AS c FROM daily_master_series").fetchone()["c"]
        finally:
            conn2.close()
        out_stats = {"master_rows": master_c, "paddy_quotes": paddy_c, "rice_quotes": rice_c}
        if restored.get("drops_replayed"):
            out_stats["cloud_drops_restored"] = int(restored["drops_replayed"])
        return out_stats

    conn.executescript(
        """
        DELETE FROM paddy_quotes;
        DELETE FROM rice_quotes;
        DELETE FROM daily_master_series;
        DELETE FROM market_events;
        DELETE FROM ingested_messages;
        """
    )

    seed_payload: Dict[str, Any] = {}
    if os.path.exists(SEED_GZ_PATH):
        with gzip.open(SEED_GZ_PATH, "rt", encoding="utf-8") as gz:
            seed_payload = json.load(gz)

    if os.path.exists(RAW_WHATSAPP_PATH):
        with open(RAW_WHATSAPP_PATH, "r", encoding="utf-8") as f:
            parsed = parse_whatsapp_corpus(f.read(), source_tag="whatsapp_intl_sms")
    elif seed_payload:
        parsed = seed_payload
    else:
        parsed = {"paddy_quotes": [], "rice_quotes": [], "market_events": []}

    paddy_quotes = list(parsed.get("paddy_quotes", []))
    apmc_seed_quotes = list(seed_payload.get("apmc_seed_quotes") or [])
    if apmc_seed_quotes:
        seen_pq = {
            (q["quote_date"], q["mandi_code"], q["variety"], q["harvest_type"], round(float(q["modal_price"]), 1))
            for q in paddy_quotes
        }
        for aq in apmc_seed_quotes:
            akey = (aq["quote_date"], aq["mandi_code"], aq["variety"], aq["harvest_type"], round(float(aq["modal_price"]), 1))
            if akey not in seen_pq:
                seen_pq.add(akey)
                paddy_quotes.append(aq)
    rice_quotes = parsed.get("rice_quotes", [])
    events = parsed.get("market_events", [])

    historical_fx = seed_payload.get("historical_fx") or {}
    historical_weather = seed_payload.get("historical_weather") or {}
    historical_mandi = seed_payload.get("historical_mandi") or {}

    conn.executemany(
        """
        INSERT INTO paddy_quotes (
            quote_date, mandi_code, mandi_name, state, region, is_western_up,
            variety, harvest_type, crop_age, min_price, max_price, modal_price,
            price_change, arrival_bags, quality_note, source
        ) VALUES (
            :quote_date, :mandi_code, :mandi_name, :state, :region, :is_western_up,
            :variety, :harvest_type, :crop_age, :min_price, :max_price, :modal_price,
            :price_change, :arrival_bags, :quality_note, :source
        )
        """,
        paddy_quotes,
    )

    conn.executemany(
        """
        INSERT INTO rice_quotes (
            quote_date, origin_region, destination, variety, grade, crop_age,
            min_price, max_price, mid_price, kett_whiteness, buyer_names,
            tonnage_mt, is_confirmed_deal, sentiment_score, source
        ) VALUES (
            :quote_date, :origin_region, :destination, :variety, :grade, :crop_age,
            :min_price, :max_price, :mid_price, :kett_whiteness, :buyer_names,
            :tonnage_mt, :is_confirmed_deal, :sentiment_score, :source
        )
        """,
        rice_quotes,
    )

    for ev_date, cat, head, fx, sent, exc in SEEDED_REGIME_EVENTS:
        conn.execute(
            """
            INSERT INTO market_events (event_date, category, headline, fx_rate, sentiment, raw_excerpt)
            VALUES (?, ?, ?, ?, ?, ?)
            """,
            (ev_date, cat, head, fx, sent, exc),
        )

    conn.executemany(
        """
        INSERT INTO market_events (event_date, category, headline, fx_rate, sentiment, raw_excerpt)
        VALUES (:event_date, :category, :headline, :fx_rate, :sentiment, :raw_excerpt)
        """,
        events,
    )

    master_rows = build_continuous_western_up_series(
        paddy_quotes,
        rice_quotes,
        events,
        historical_fx=historical_fx,
        historical_weather=historical_weather,
        historical_mandi=historical_mandi,
    )
    conn.executemany(
        """
        INSERT OR REPLACE INTO daily_master_series (
            series_date, variety, paddy_combine_up, paddy_combine_bellwether,
            rice_sella_up, rice_golden_sella_up, up_arrival_bags, exporter_deals,
            sentiment_index, usd_inr, ramadan_impulse, data_source, regime_note
        ) VALUES (
            :series_date, :variety, :paddy_combine_up, :paddy_combine_bellwether,
            :rice_sella_up, :rice_golden_sella_up, :up_arrival_bags, :exporter_deals,
            :sentiment_index, :usd_inr, :ramadan_impulse, :data_source, :regime_note
        )
        """,
        master_rows,
    )

    # Seed realistic Western UP Mill Godown Inventory Lots if empty
    lot_cnt = conn.execute("SELECT COUNT(*) AS c FROM inventory_lots").fetchone()["c"]
    if lot_cnt == 0:
        now_s = dt.datetime.now().isoformat(timespec="seconds")
        sample_lots = [
            (now_s, "GODOWN-A1", "1718", "paddy_combine", "Khair Mandi (Aligarh)", 4200.0, 4420.0, "2026-11-04", 15.8, "Kharif 2026 Combine FAQ stack for Golden Sella run"),
            (now_s, "GODOWN-A2", "1509", "paddy_combine", "Jahangirabad Mandi (Bulandshahr)", 5500.0, 3980.0, "2026-10-18", 15.2, "Early October Combine procurement — low driage"),
            (now_s, "GODOWN-B1", "1718", "rice_golden_sella", "In-House Sella Line 1", 1800.0, 9180.0, "2026-11-12", 12.2, "50kg PP Export Grade A+ (KETT 32+)"),
            (now_s, "GODOWN-B2", "1121", "paddy_combine", "Aligarh / Najafgarh Border", 2100.0, 4960.0, "2026-11-15", 15.4, "Premium extra-long lot reserved for Gulf Golden Sella"),
        ]
        conn.executemany(
            """
            INSERT INTO inventory_lots (
                created_at, lot_code, variety, asset_type, mandi_origin,
                quantity_qtl, buy_price_qtl, buy_date, moisture_pct, notes
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            sample_lots,
        )

    conn.commit()
    bump_db_epoch()
    stats = {
        "master_rows": len(master_rows),
        "paddy_quotes": len(paddy_quotes),
        "rice_quotes": len(rice_quotes),
        "events": len(events) + len(SEEDED_REGIME_EVENTS),
    }
    conn.close()

    # Restore durable user-ingested WhatsApp drops & Godown stacks from Cloud Storage when running on Cloud Run
    restored = restore_cloud_state_if_enabled(db_path=db_path)
    if restored.get("drops_replayed"):
        stats["cloud_drops_restored"] = int(restored["drops_replayed"])
    return stats


def sync_cloud_state_if_enabled(db_path: str = DB_PATH) -> bool:
    """Persist all live WhatsApp drops and inventory_lots to GCS when active for canonical DB_PATH."""
    bucket = get_active_gcs_bucket(db_path, CANONICAL_PROD_DB_PATH)
    if not bucket:
        return False
    with DB_WRITE_LOCK:
        conn = get_connection(db_path)
        try:
            init_schema(conn)
            drops = [
                dict(r)
                for r in conn.execute(
                    "SELECT content_hash, ingested_at, source, raw_text FROM ingested_messages WHERE raw_text IS NOT NULL AND raw_text != '' ORDER BY ingested_at ASC"
                ).fetchall()
            ]
            lots = [
                dict(r)
                for r in conn.execute("SELECT * FROM inventory_lots ORDER BY id ASC").fetchall()
            ]
        finally:
            conn.close()

    payload = {
        "version": 1,
        "updated_at": dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "whatsapp_drops": [
            {
                "content_hash": d["content_hash"],
                "ingested_at": d["ingested_at"],
                "source": d["source"],
                "raw_text": redact_sensitive_numbers(d["raw_text"] or ""),
            }
            for d in drops
        ],
        "inventory_lots": lots,
    }
    return upload_gcs_state(bucket, payload)


def restore_cloud_state_if_enabled(db_path: str = DB_PATH) -> Dict[str, int]:
    """Replay durable WhatsApp drops and inventory_lots from GCS on container startup."""
    bucket = get_active_gcs_bucket(db_path, CANONICAL_PROD_DB_PATH)
    if not bucket:
        return {"drops_replayed": 0, "lots_restored": 0}
    state = download_gcs_state(bucket)
    if not state:
        return {"drops_replayed": 0, "lots_restored": 0}

    drops_replayed = 0
    for drop in state.get("whatsapp_drops") or []:
        raw_t = str((drop or {}).get("raw_text") or "").strip()
        if not raw_t:
            continue
        try:
            res = _ingest_live_whatsapp_text_unlocked(raw_t, db_path=db_path, sync_cloud=False)
            if not res.get("duplicate_skipped"):
                drops_replayed += 1
        except Exception:
            continue

    saved_lots = state.get("inventory_lots")
    lots_restored = 0
    if isinstance(saved_lots, list) and len(saved_lots) > 0:
        conn = get_connection(db_path)
        try:
            init_schema(conn)
            conn.execute("DELETE FROM inventory_lots;")
            for lt in saved_lots:
                if not isinstance(lt, dict):
                    continue
                conn.execute(
                    """
                    INSERT INTO inventory_lots (
                        created_at, lot_code, variety, asset_type, mandi_origin,
                        quantity_qtl, buy_price_qtl, buy_date, moisture_pct, notes
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        str(lt.get("created_at") or dt.datetime.now().isoformat(timespec="seconds")),
                        str(lt.get("lot_code") or "LOT-1"),
                        str(lt.get("variety") or "1718"),
                        str(lt.get("asset_type") or "paddy_combine"),
                        str(lt.get("mandi_origin") or "Khair Mandi (UP)"),
                        float(lt.get("quantity_qtl") or 1000.0),
                        float(lt.get("buy_price_qtl") or 4450.0),
                        str(lt.get("buy_date") or dt.date.today().isoformat()),
                        float(lt.get("moisture_pct") or 15.0),
                        str(lt.get("notes") or ""),
                    ),
                )
                lots_restored += 1
            conn.commit()
        finally:
            conn.close()

    return {"drops_replayed": drops_replayed, "lots_restored": lots_restored}


def ensure_contiguous_daily_master_series(
    conn: sqlite3.Connection,
    target_date_str: str,
    fx_override: Optional[float] = None,
) -> int:
    """
    Ensure daily_master_series has zero missing calendar dates between MAX(series_date)
    and target_date_str (inclusive, using INSERT OR IGNORE) for every variety (1718, 1121, 1509),
    preserving positional lag indexing (idx - 7, idx - 21, idx - 365) in forecaster.py.
    """
    try:
        target_d = dt.date.fromisoformat(target_date_str)
    except ValueError:
        return 0

    max_d = max_allowed_market_date()
    if target_d > max_d:
        target_d = max_d

    inserted = 0
    for var in ("1718", "1121", "1509"):
        latest = conn.execute(
            "SELECT * FROM daily_master_series WHERE variety = ? ORDER BY series_date DESC LIMIT 1",
            (var,),
        ).fetchone()
        if not latest:
            continue
        latest_d = dt.date.fromisoformat(latest["series_date"])
        if latest_d >= target_d:
            continue
        bounded_target_d = min(target_d, latest_d + dt.timedelta(days=180))

        cur_d = latest_d + dt.timedelta(days=1)
        fx_val = float(fx_override) if fx_override else float(latest["usd_inr"])
        while cur_d <= bounded_target_d:
            cur_s = cur_d.isoformat()
            conn.execute(
                """
                INSERT OR IGNORE INTO daily_master_series (
                    series_date, variety, paddy_combine_up, paddy_combine_bellwether,
                    rice_sella_up, rice_golden_sella_up, up_arrival_bags, exporter_deals,
                    sentiment_index, usd_inr, ramadan_impulse, data_source, regime_note
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cur_s,
                    var,
                    float(latest["paddy_combine_up"]),
                    float(latest["paddy_combine_bellwether"]),
                    float(latest["rice_sella_up"]),
                    float(latest["rice_golden_sella_up"]),
                    int(latest["up_arrival_bags"]),
                    0,
                    0.0,
                    fx_val,
                    ramadan_restock_impulse(cur_d),
                    "regime_backfill",
                    "Calendar continuity fill between observed sessions",
                ),
            )
            inserted += 1
            cur_d += dt.timedelta(days=1)
    return inserted


def ingest_live_whatsapp_text(raw_text: str, db_path: str = DB_PATH) -> Dict[str, Any]:
    """
    Real-time ingestion endpoint when the mill owner pastes new WhatsApp broker dispatches.
    Deduplicates by SHA-256 content hash and row-level natural keys, bounds future dates,
    fills calendar gaps contiguously, updates daily_master_series, syncs durable Cloud Storage
    state when running on Cloud Run, and returns summary.
    """
    with DB_WRITE_LOCK:
        return _ingest_live_whatsapp_text_unlocked(raw_text, db_path=db_path, sync_cloud=True)


def _ingest_live_whatsapp_text_unlocked(
    raw_text: str,
    db_path: str = DB_PATH,
    sync_cloud: bool = True,
) -> Dict[str, Any]:
    parsed = parse_whatsapp_corpus(raw_text, source_tag="live_broker_drop")
    max_date = max_allowed_market_date()
    for item in (*parsed["paddy_quotes"], *parsed["rice_quotes"]):
        d_str = item.get("quote_date") or ""
        try:
            d_val = dt.date.fromisoformat(d_str)
        except ValueError as exc:
            raise ValueError(f"Invalid quote date: {d_str}") from exc
        if d_val > max_date or d_val < MIN_MARKET_DATE:
            raise ValueError(
                f"Quote date {d_str} is outside allowed market window ({MIN_MARKET_DATE.isoformat()} to {max_date.isoformat()})"
            )
    for ev in parsed["market_events"]:
        d_str = ev.get("event_date") or ""
        try:
            d_val = dt.date.fromisoformat(d_str)
        except ValueError as exc:
            raise ValueError(f"Invalid event date: {d_str}") from exc
        if d_val > max_date or d_val < MIN_MARKET_DATE:
            raise ValueError(
                f"Event date {d_str} is outside allowed market window ({MIN_MARKET_DATE.isoformat()} to {max_date.isoformat()})"
            )

    conn = get_connection(db_path)
    try:
        init_schema(conn)

        norm_text = "\n".join(ln.strip() for ln in raw_text.strip().splitlines())
        content_hash = hashlib.sha256(norm_text.encode("utf-8")).hexdigest()
        already = conn.execute(
            "SELECT 1 FROM ingested_messages WHERE content_hash = ?",
            (content_hash,),
        ).fetchone()
        if already:
            return {
                "paddy_extracted": 0,
                "rice_extracted": 0,
                "events_extracted": 0,
                "affected_dates": [],
                "duplicate_skipped": True,
                "sample_paddy": [],
                "sample_rice": [],
            }

        p_quotes: List[Dict[str, Any]] = []
        r_quotes: List[Dict[str, Any]] = []
        evs: List[Dict[str, Any]] = []

        for q in parsed["paddy_quotes"]:
            exists = conn.execute(
                """
                SELECT 1 FROM paddy_quotes
                WHERE quote_date = ? AND mandi_code = ? AND variety = ? AND harvest_type = ?
                  AND ABS(min_price - ?) < 0.01 AND ABS(max_price - ?) < 0.01 AND ABS(modal_price - ?) < 0.01
                LIMIT 1
                """,
                (q["quote_date"], q["mandi_code"], q["variety"], q["harvest_type"], q["min_price"], q["max_price"], q["modal_price"]),
            ).fetchone()
            if not exists:
                p_quotes.append(q)

        for rq in parsed["rice_quotes"]:
            exists = conn.execute(
                """
                SELECT 1 FROM rice_quotes
                WHERE quote_date = ? AND origin_region = ? AND variety = ? AND grade = ?
                  AND ABS(min_price - ?) < 0.01 AND ABS(max_price - ?) < 0.01 AND COALESCE(buyer_names, '') = ?
                LIMIT 1
                """,
                (rq["quote_date"], rq["origin_region"], rq["variety"], rq["grade"], rq["min_price"], rq["max_price"], rq.get("buyer_names") or ""),
            ).fetchone()
            if not exists:
                r_quotes.append(rq)

        for ev in parsed["market_events"]:
            exists = conn.execute(
                """
                SELECT 1 FROM market_events
                WHERE event_date = ? AND category = ? AND headline = ?
                LIMIT 1
                """,
                (ev["event_date"], ev["category"], ev["headline"]),
            ).fetchone()
            if not exists:
                evs.append(ev)

        if p_quotes:
            conn.executemany(
                """
                INSERT INTO paddy_quotes (
                    quote_date, mandi_code, mandi_name, state, region, is_western_up,
                    variety, harvest_type, crop_age, min_price, max_price, modal_price,
                    price_change, arrival_bags, quality_note, source
                ) VALUES (
                    :quote_date, :mandi_code, :mandi_name, :state, :region, :is_western_up,
                    :variety, :harvest_type, :crop_age, :min_price, :max_price, :modal_price,
                    :price_change, :arrival_bags, :quality_note, :source
                )
                """,
                p_quotes,
            )
        if r_quotes:
            conn.executemany(
                """
                INSERT INTO rice_quotes (
                    quote_date, origin_region, destination, variety, grade, crop_age,
                    min_price, max_price, mid_price, kett_whiteness, buyer_names,
                    tonnage_mt, is_confirmed_deal, sentiment_score, source
                ) VALUES (
                    :quote_date, :origin_region, :destination, :variety, :grade, :crop_age,
                    :min_price, :max_price, :mid_price, :kett_whiteness, :buyer_names,
                    :tonnage_mt, :is_confirmed_deal, :sentiment_score, :source
                )
                """,
                r_quotes,
            )
        if evs:
            conn.executemany(
                """
                INSERT INTO market_events (event_date, category, headline, fx_rate, sentiment, raw_excerpt)
                VALUES (:event_date, :category, :headline, :fx_rate, :sentiment, :raw_excerpt)
                """,
                evs,
            )

        affected_dates = sorted(
            {q["quote_date"] for q in p_quotes} | {q["quote_date"] for q in r_quotes}
        )
        for d_str in affected_dates:
            ensure_contiguous_daily_master_series(conn, d_str)
            for var in ("1718", "1121", "1509"):
                prev = conn.execute(
                    """
                    SELECT * FROM daily_master_series
                    WHERE variety = ? AND series_date <= ?
                    ORDER BY series_date DESC LIMIT 1
                    """,
                    (var, d_str),
                ).fetchone()
                if not prev:
                    continue
                p_up = float(prev["paddy_combine_up"])
                p_bell = float(prev["paddy_combine_bellwether"])
                s_up = float(prev["rice_sella_up"])
                g_up = float(prev["rice_golden_sella_up"])
                bags = int(prev["up_arrival_bags"])
                deals = int(prev["exporter_deals"])

                up_p = [
                    q["modal_price"] - (0.0 if q["harvest_type"] == "COMBINED" else 320.0)
                    for q in p_quotes
                    if q["quote_date"] == d_str and q["variety"] == var and q["is_western_up"]
                ]
                bell_p = [
                    q["modal_price"] - (0.0 if q["harvest_type"] == "COMBINED" else 320.0)
                    for q in p_quotes
                    if q["quote_date"] == d_str and q["variety"] == var and not q["is_western_up"]
                ]
                sella_r = [
                    rq["mid_price"] - (0.0 if "UP" in rq["origin_region"] else 110.0)
                    for rq in r_quotes
                    if rq["quote_date"] == d_str and rq["variety"] == var and rq["grade"] == "SELLA"
                ]
                gold_r = [
                    rq["mid_price"] - (0.0 if "UP" in rq["origin_region"] else 110.0)
                    for rq in r_quotes
                    if rq["quote_date"] == d_str and rq["variety"] == var and rq["grade"] == "GOLDEN_SELLA"
                ]
                new_bags = sum(
                    q["arrival_bags"] or 0
                    for q in p_quotes
                    if q["quote_date"] == d_str and q["is_western_up"]
                )

                if up_p:
                    p_up = round(0.75 * (sum(up_p) / len(up_p)) + 0.25 * p_up, 1)
                if bell_p:
                    p_bell = round(0.75 * (sum(bell_p) / len(bell_p)) + 0.25 * p_bell, 1)
                if sella_r:
                    s_up = round(0.75 * (sum(sella_r) / len(sella_r)) + 0.25 * s_up, 1)
                if gold_r:
                    g_up = round(0.75 * (sum(gold_r) / len(gold_r)) + 0.25 * g_up, 1)
                elif sella_r:
                    g_up = round(s_up + (730.0 if var == "1718" else (910.0 if var == "1121" else 790.0)), 1)
                if new_bags > 0:
                    bags = new_bags

                conn.execute(
                    """
                    INSERT OR REPLACE INTO daily_master_series (
                        series_date, variety, paddy_combine_up, paddy_combine_bellwether,
                        rice_sella_up, rice_golden_sella_up, up_arrival_bags, exporter_deals,
                        sentiment_index, usd_inr, ramadan_impulse, data_source, regime_note
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        d_str, var, p_up, p_bell, s_up, g_up, bags,
                        deals + sum(1 for rq in r_quotes if rq["quote_date"] == d_str and rq["variety"] == var),
                        float(prev["sentiment_index"]), float(prev["usd_inr"]),
                        ramadan_restock_impulse(dt.date.fromisoformat(d_str)),
                        "whatsapp_direct",
                        "Updated via Live WhatsApp Broker Feed",
                    ),
                )

        conn.execute(
            """
            INSERT OR REPLACE INTO ingested_messages (
                content_hash, ingested_at, source, paddy_count, rice_count, event_count, raw_text
            ) VALUES (?, ?, ?, ?, ?, ?, ?)
            """,
            (
                content_hash,
                dt.datetime.now(dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
                "live_broker_drop",
                len(p_quotes),
                len(r_quotes),
                len(evs),
                redact_sensitive_numbers(norm_text),
            ),
        )

        conn.commit()
        if p_quotes or r_quotes or evs:
            bump_db_epoch()
        persisted_cloud = False
        if sync_cloud and (p_quotes or r_quotes or evs):
            persisted_cloud = sync_cloud_state_if_enabled(db_path=db_path)
        return {
            "paddy_extracted": len(p_quotes),
            "rice_extracted": len(r_quotes),
            "events_extracted": len(evs),
            "affected_dates": affected_dates,
            "duplicate_skipped": False,
            "persisted_cloud": persisted_cloud,
            "sample_paddy": p_quotes[:8],
            "sample_rice": r_quotes[:8],
        }
    finally:
        conn.close()


def persist_live_market_updates(
    sync_bundle: Dict[str, Any],
    db_path: str = DB_PATH,
) -> Dict[str, Any]:
    """
    Persist newly fetched live paddy quotes, SNTC rice quotes, and live FX/weather dates
    into SQLite with natural-key deduplication and contiguous daily calendar fill.
    """
    with DB_WRITE_LOCK:
        return _persist_live_market_updates_unlocked(sync_bundle, db_path=db_path)


def _persist_live_market_updates_unlocked(
    sync_bundle: Dict[str, Any],
    db_path: str = DB_PATH,
) -> Dict[str, Any]:
    conn = get_connection(db_path)
    try:
        init_schema(conn)

        fetched_paddy: List[Dict[str, Any]] = list(sync_bundle.get("fetched_paddy_quotes") or [])
        fetched_rice: List[Dict[str, Any]] = list(sync_bundle.get("fetched_rice_quotes") or [])
        fx_rate = float(sync_bundle.get("fx_rate") or 92.99)
        fx_date = str(sync_bundle.get("fx_date") or "")
        fx_is_live = bool(sync_bundle.get("fx_is_live"))
        weather_date = str(sync_bundle.get("weather_date") or "")
        weather_is_live = bool(sync_bundle.get("weather_is_live"))

        new_paddy: List[Dict[str, Any]] = []
        for q in fetched_paddy:
            exists = conn.execute(
                """
                SELECT 1 FROM paddy_quotes
                WHERE quote_date = ? AND mandi_code = ? AND variety = ? AND harvest_type = ?
                  AND ABS(modal_price - ?) < 0.1 AND source = ?
                LIMIT 1
                """,
                (q["quote_date"], q["mandi_code"], q["variety"], q["harvest_type"], q["modal_price"], q["source"]),
            ).fetchone()
            if not exists:
                new_paddy.append(q)

        new_rice: List[Dict[str, Any]] = []
        for rq in fetched_rice:
            exists = conn.execute(
                """
                SELECT 1 FROM rice_quotes
                WHERE quote_date = ? AND origin_region = ? AND variety = ? AND grade = ?
                  AND ABS(mid_price - ?) < 0.1 AND source = ?
                LIMIT 1
                """,
                (rq["quote_date"], rq["origin_region"], rq["variety"], rq["grade"], rq["mid_price"], rq["source"]),
            ).fetchone()
            if not exists:
                new_rice.append(rq)

        if new_paddy:
            conn.executemany(
                """
                INSERT INTO paddy_quotes (
                    quote_date, mandi_code, mandi_name, state, region, is_western_up,
                    variety, harvest_type, crop_age, min_price, max_price, modal_price,
                    price_change, arrival_bags, quality_note, source
                ) VALUES (
                    :quote_date, :mandi_code, :mandi_name, :state, :region, :is_western_up,
                    :variety, :harvest_type, :crop_age, :min_price, :max_price, :modal_price,
                    :price_change, :arrival_bags, :quality_note, :source
                )
                """,
                new_paddy,
            )

        if new_rice:
            conn.executemany(
                """
                INSERT INTO rice_quotes (
                    quote_date, origin_region, destination, variety, grade, crop_age,
                    min_price, max_price, mid_price, kett_whiteness, buyer_names,
                    tonnage_mt, is_confirmed_deal, sentiment_score, source
                ) VALUES (
                    :quote_date, :origin_region, :destination, :variety, :grade, :crop_age,
                    :min_price, :max_price, :mid_price, :kett_whiteness, :buyer_names,
                    :tonnage_mt, :is_confirmed_deal, :sentiment_score, :source
                )
                """,
                new_rice,
            )

        max_row = conn.execute("SELECT MAX(series_date) AS md FROM daily_master_series").fetchone()
        max_existing_date = max_row["md"] if max_row and max_row["md"] else "2026-11-27"
        max_allowed_str = max_allowed_market_date().isoformat()

        quote_dates = {q["quote_date"] for q in new_paddy} | {rq["quote_date"] for rq in new_rice}
        live_dates = set(quote_dates)
        if fx_is_live and fx_date:
            live_dates.add(fx_date)
        if weather_is_live and weather_date:
            live_dates.add(weather_date)

        # Keep dates that are at or after existing series frontier, or where fresh quotes arrived, within allowed horizon
        candidate_dates = sorted(
            d for d in live_dates
            if d and d <= max_allowed_str and (d >= max_existing_date or d in quote_dates)
        )

        series_rows_updated = 0
        affected_dates: List[str] = []
        if candidate_dates:
            max_target = max(candidate_dates)
            gap_inserted = ensure_contiguous_daily_master_series(
                conn,
                max_target,
                fx_override=(fx_rate if fx_is_live else None),
            )
            if gap_inserted > 0:
                series_rows_updated += gap_inserted

            for d_str in candidate_dates:
                day_had_update = False
                for var in ("1718", "1121", "1509"):
                    existing_row = conn.execute(
                        "SELECT * FROM daily_master_series WHERE variety = ? AND series_date = ?",
                        (var, d_str),
                    ).fetchone()
                    prev = existing_row or conn.execute(
                        "SELECT * FROM daily_master_series WHERE variety = ? AND series_date < ? ORDER BY series_date DESC LIMIT 1",
                        (var, d_str),
                    ).fetchone()
                    if not prev:
                        continue

                    p_up = float(prev["paddy_combine_up"])
                    p_bell = float(prev["paddy_combine_bellwether"])
                    s_up = float(prev["rice_sella_up"])
                    g_up = float(prev["rice_golden_sella_up"])
                    cur_fx = float(prev["usd_inr"])
                    new_fx = fx_rate if fx_is_live else cur_fx

                    up_p = [
                        float(q["modal_price"]) - (0.0 if q["harvest_type"] == "COMBINED" else 310.0)
                        for q in new_paddy
                        if q["quote_date"] == d_str
                        and q["variety"] == var
                        and q["is_western_up"]
                        and str(q.get("source") or "") not in ("kisandeals_apmc", "kisandeals_apmc_generic")
                    ]
                    bell_p = [
                        float(q["modal_price"]) - (0.0 if q["harvest_type"] == "COMBINED" else 310.0)
                        for q in new_paddy
                        if q["quote_date"] == d_str and q["variety"] == var and not q["is_western_up"]
                    ]
                    sella_r = [
                        float(rq["mid_price"]) - (0.0 if "UP" in rq["origin_region"] else 110.0)
                        for rq in new_rice
                        if rq["quote_date"] == d_str and rq["variety"] == var and rq["grade"] == "SELLA"
                    ]
                    gold_r = [
                        float(rq["mid_price"]) - (0.0 if "UP" in rq["origin_region"] else 110.0)
                        for rq in new_rice
                        if rq["quote_date"] == d_str and rq["variety"] == var and rq["grade"] == "GOLDEN_SELLA"
                    ]

                    if up_p:
                        p_up = round(0.70 * (sum(up_p) / len(up_p)) + 0.30 * p_up, 1)
                    if bell_p:
                        p_bell = round(0.70 * (sum(bell_p) / len(bell_p)) + 0.30 * p_bell, 1)
                    if sella_r:
                        s_up = round(0.70 * (sum(sella_r) / len(sella_r)) + 0.30 * s_up, 1)
                    if gold_r:
                        g_up = round(0.70 * (sum(gold_r) / len(gold_r)) + 0.30 * g_up, 1)

                    has_val_change = bool(up_p or bell_p or sella_r or gold_r) or (fx_is_live and abs(new_fx - cur_fx) >= 0.005)
                    is_new_or_fill = (existing_row is None) or (existing_row["data_source"] == "regime_backfill")

                    if not has_val_change and not is_new_or_fill:
                        continue

                    if existing_row and existing_row["data_source"] == "whatsapp_direct":
                        src_tag = "whatsapp_direct"
                        reg_note = existing_row["regime_note"]
                    else:
                        src_tag = "live_api_verified"
                        reg_note = "Updated via Live FX / Weather / Mandi / SNTC Sync"

                    conn.execute(
                        """
                        INSERT OR REPLACE INTO daily_master_series (
                            series_date, variety, paddy_combine_up, paddy_combine_bellwether,
                            rice_sella_up, rice_golden_sella_up, up_arrival_bags, exporter_deals,
                            sentiment_index, usd_inr, ramadan_impulse, data_source, regime_note
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            d_str,
                            var,
                            p_up,
                            p_bell,
                            s_up,
                            g_up,
                            int(prev["up_arrival_bags"]),
                            int(prev["exporter_deals"]),
                            float(prev["sentiment_index"]),
                            round(new_fx, 3),
                            ramadan_restock_impulse(dt.date.fromisoformat(d_str)),
                            src_tag,
                            reg_note,
                        ),
                    )
                    series_rows_updated += 1
                    day_had_update = True
                if day_had_update or d_str in quote_dates:
                    affected_dates.append(d_str)

        conn.commit()
        if new_paddy or new_rice or series_rows_updated > 0:
            bump_db_epoch()
    finally:
        conn.close()

    data_changed = bool(new_paddy or new_rice or series_rows_updated > 0)
    return {
        "new_paddy_quotes": len(new_paddy),
        "new_rice_quotes": len(new_rice),
        "series_rows_updated": series_rows_updated,
        "affected_dates": sorted(set(affected_dates)),
        "data_changed": data_changed,
    }


def get_db_source_stats(db_path: str = DB_PATH) -> Dict[str, Any]:
    if not os.path.exists(db_path):
        return {
            "whatsapp_quote_count": 0,
            "live_drop_count": 0,
            "latest_whatsapp_date": "2026-11-27",
            "latest_master_date": "2026-11-27",
            "latest_fx_rate": 92.99,
            "latest_fx_date": "2026-11-27",
        }
    conn = get_connection(db_path)
    try:
        init_schema(conn)
        wa_pq = conn.execute(
            "SELECT COUNT(*) AS c, MAX(quote_date) AS md FROM paddy_quotes WHERE source IN ('whatsapp_intl_sms', 'whatsapp_export', 'live_broker_drop')"
        ).fetchone()
        wa_rq = conn.execute(
            "SELECT COUNT(*) AS c, MAX(quote_date) AS md FROM rice_quotes WHERE source IN ('whatsapp_intl_sms', 'whatsapp_export', 'live_broker_drop')"
        ).fetchone()
        live_drops = conn.execute("SELECT COUNT(*) AS c FROM ingested_messages").fetchone()["c"]
        ms_row = conn.execute(
            "SELECT series_date, usd_inr FROM daily_master_series ORDER BY series_date DESC LIMIT 1"
        ).fetchone()

        wa_dates = [d for d in (wa_pq["md"], wa_rq["md"]) if d]
        return {
            "whatsapp_quote_count": int(wa_pq["c"] or 0) + int(wa_rq["c"] or 0),
            "live_drop_count": int(live_drops or 0),
            "latest_whatsapp_date": max(wa_dates) if wa_dates else "2026-11-27",
            "latest_master_date": ms_row["series_date"] if ms_row else "2026-11-27",
            "latest_fx_rate": float(ms_row["usd_inr"]) if ms_row else 92.99,
            "latest_fx_date": ms_row["series_date"] if ms_row else "2026-11-27",
        }
    finally:
        conn.close()
