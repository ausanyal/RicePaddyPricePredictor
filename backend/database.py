"""
SQLite3 Market Lakehouse & Mill Operations Persistence Layer.
"""

from __future__ import annotations

import datetime as dt
import gzip
import json
import os
import sqlite3
from typing import Any, Dict, List, Optional

from .historical_scraper import build_continuous_western_up_series
from .parser import MANDI_DIRECTORY, parse_whatsapp_corpus

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DB_PATH = os.path.join(BASE_DIR, "data", "basmati_intelligence.db")
RAW_WHATSAPP_PATH = os.path.join(
    BASE_DIR, "data", "raw", "WhatsApp Chat with INTERNATIONAL SMS (C).txt"
)
SEED_GZ_PATH = os.path.join(BASE_DIR, "data", "seed_market_data.json.gz")


def get_connection(db_path: str = DB_PATH) -> sqlite3.Connection:
    os.makedirs(os.path.dirname(db_path), exist_ok=True)
    conn = sqlite3.connect(db_path, timeout=15.0)
    conn.row_factory = sqlite3.Row
    # Use DELETE journal on Cloud Run container overlayfs (where K_SERVICE is set) and WAL locally
    jmode = "DELETE" if os.environ.get("K_SERVICE") else "WAL"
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
        """
    )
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
    conn = get_connection(db_path)
    init_schema(conn)

    existing = conn.execute("SELECT COUNT(*) AS c FROM daily_master_series").fetchone()["c"]
    if existing > 0 and not force:
        paddy_c = conn.execute("SELECT COUNT(*) AS c FROM paddy_quotes").fetchone()["c"]
        rice_c = conn.execute("SELECT COUNT(*) AS c FROM rice_quotes").fetchone()["c"]
        conn.close()
        return {"master_rows": existing, "paddy_quotes": paddy_c, "rice_quotes": rice_c}

    conn.executescript(
        """
        DELETE FROM paddy_quotes;
        DELETE FROM rice_quotes;
        DELETE FROM daily_master_series;
        DELETE FROM market_events;
        """
    )

    if os.path.exists(RAW_WHATSAPP_PATH):
        with open(RAW_WHATSAPP_PATH, "r", encoding="utf-8") as f:
            parsed = parse_whatsapp_corpus(f.read(), source_tag="whatsapp_intl_sms")
    elif os.path.exists(SEED_GZ_PATH):
        with gzip.open(SEED_GZ_PATH, "rt", encoding="utf-8") as gz:
            parsed = json.load(gz)
    else:
        parsed = {"paddy_quotes": [], "rice_quotes": [], "market_events": []}
    paddy_quotes = parsed["paddy_quotes"]
    rice_quotes = parsed["rice_quotes"]
    events = parsed["market_events"]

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
        events[:80],
    )

    master_rows = build_continuous_western_up_series(paddy_quotes, rice_quotes, events)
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
    stats = {
        "master_rows": len(master_rows),
        "paddy_quotes": len(paddy_quotes),
        "rice_quotes": len(rice_quotes),
        "events": len(events) + len(SEEDED_REGIME_EVENTS),
    }
    conn.close()
    return stats


def ingest_live_whatsapp_text(raw_text: str, db_path: str = DB_PATH) -> Dict[str, Any]:
    """
    Real-time ingestion endpoint when the mill owner pastes new WhatsApp broker dispatches.
    Parses quotes, appends to SQLite, updates/extends daily_master_series, and returns summary.
    """
    parsed = parse_whatsapp_corpus(raw_text, source_tag="live_broker_drop")
    conn = get_connection(db_path)
    p_quotes = parsed["paddy_quotes"]
    r_quotes = parsed["rice_quotes"]
    evs = parsed["market_events"]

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

    # Recompute master series for affected dates or latest date
    affected_dates = sorted(
        {q["quote_date"] for q in p_quotes} | {q["quote_date"] for q in r_quotes}
    )
    for d_str in affected_dates:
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
                    float(prev["ramadan_impulse"]), "live_broker_drop",
                    "Updated via Live WhatsApp Broker Feed",
                ),
            )

    conn.commit()
    conn.close()
    return {
        "paddy_extracted": len(p_quotes),
        "rice_extracted": len(r_quotes),
        "events_extracted": len(evs),
        "affected_dates": affected_dates,
        "sample_paddy": p_quotes[:8],
        "sample_rice": r_quotes[:8],
    }
