# DhanyaQuant UP — Rice-Mill Domain Audit, Technical Architecture Baseline & Live Sourcing Governance

**Prepared for:** Paddy Rice Mill Private Limited (Western UP — Combine Paddy, Sella & Golden Sella across Pusa Basmati `1718`, `1121`, and `1509`)  
**Scope:** Synthesis of codebase audit (V1 baseline vs. V2 target), 16-platform Indian/global agri-commodity & rice-mill ecosystem review, and commercial live-data governance.

---

## 1. Executive Summary & Concise Answers to the Three Technical Questions (V1 vs. V2)

### Q1. Does loading the page fetch new data for "Western UP Mandi Landed-Cost Arbitrage (1718)"?
- **V1 Behavior (Baseline):** **No.** On page load, `frontend/app.js` called `GET /api/intelligence?cluster=aligarh`, which served `_CACHED_BASE_SNAPSHOT` built once at server startup from local SQLite (`paddy_quotes` + `daily_master_series`). `sync_live_internet_feeds()` ran only once on cold cache warmup, checked only Open-Meteo weather, `open.er-api.com` FX, and a raw regex count on `sntcgroup.com/live-prices`, failed silently on macOS SSL, and **never** fetched mandi paddy prices or updated SQLite. `compute_mandi_arbitrage_table()` in `backend/forecaster.py` read exclusively from SQLite with a hardcoded `quote_date >= '2026-11-01'` floor.
- **V2 Target Behavior (M1–M3):** **Yes — via TTL-bounded auto-refresh & manual sync.** `GET /api/intelligence` checks a thread-safe TTL (`LIVE_SYNC_TTL_SECONDS = 1200`, or immediate on `?refresh=1`), executes concurrent bounded pulls across FX, Western UP weather, public mandi feeds (`data.gov.in` Agmarknet when `DATA_GOV_API_KEY` is configured + public UP Basmati HTML fallback), and SNTC structured tables via `backend/live_sources.py`, persists new quotes into SQLite (`persist_live_market_updates()`), rolls the arbitrage window dynamically relative to `MAX(quote_date)`, and stamps every feed with explicit `status` (`live` | `cached_fallback` | `unavailable`), `as_of_date`, and `synced_at`. Note that Combine-vs-Hath splits and local *arthiya* arrival bag counts still rely on WhatsApp broker ingestion (`POST /api/ingest-whatsapp`) where public APMC feeds omit harvest method.

### Q2. How is "Multi-Horizon Price Forecast & Conformal Probability Fan" calculated? Is there high confidence? What are the algorithm and prior art?
- **Algorithm (`backend/forecaster.py`):**
  - **Direct multi-horizon delta regression** across `HORIZON_GRID = [1, 7, 14, 30, 60, 90]` predicting $\Delta y_{t,h} = P_{t+h} - P_t$ independently for 9 series (`1718`, `1121`, `1509` × `paddy_combine_up`, `rice_sella_up`, `rice_golden_sella_up`), with 12 causal/calendar features (`mom_7`, `mom_21`, `bell_spread`, `vecm_gap`, `golden_spread`, `arrival_pressure`, `ram_fut`, `cyc_sin`, `cyc_cos`, `fx_cushion`, `buyer_pulse`, intercept).
  - **3-Model Blended Ensemble:** (1) L2-regularized **Ridge Regression** (`l2_penalty=12.0`), (2) pure-Python **Depth-2 Gradient Boosted Regression Trees** (`BoostedDepth2Ensemble`), and (3) **Year-over-Year Seasonal Analog** ($t - 365k$).
  - **Uncertainty Fan:** **Split Conformal Prediction** computing nonconformity residuals $|P_{t+h} - \hat{P}_{t+h}|$ on a calibration slice to form `P10`–`P90` bands around `P50`.
- **Prior Art:**
  - Direct multi-horizon forecasting (Marcellino, Stock & Watson 2006; Chevillon 2007)
  - HAR-X multi-scale autoregressive terms (Corsi 2009) + Ridge Regression (Hoerl & Kennard 1970)
  - VECM cointegration error-correction (Engle & Granger 1987)
  - Gradient Boosted Regression Trees (Friedman 2001)
  - Inductive / Split Conformal Prediction (Papadopoulos et al. 2002; Vovk, Gammerman & Shafer 2005; Lei et al. 2018) and time-series Adaptive Conformal Inference (Gibbs & Candès 2021; Xu & Xie 2021).
- **Is there HIGH confidence? No — and V1 overstated certainty:**
  1. **Synthetic backfill dominance in V1:** `4,044 / 4,239` rows (`95.4%`) in `daily_master_series` (`2023-01-15` to `2026-09-23`) were smooth cosine+sine interpolations between 18 anchor nodes, with only 65 real WhatsApp days (`2026-09-24` to `2026-11-27`).
  2. **Negative OOS RMSE skill in V1:** On 6 of 9 series, model RMSE exceeded a Naive Random Walk (`skill_vs_naive_pct` down to `-65.6%` at 30D on `1718 rice_sella_up`).
  3. **In-sample conformal coverage tautology in V1:** Checking `abs_resids <= q_radius` on the same calibration array used to extract the 82nd-percentile quantile guaranteed `83.3%` reported coverage regardless of true out-of-sample performance, and long horizons (`60d`, `90d`) trained/calibrated on smooth synthetic anchors produced inverted shrinking bands.
  - **V2 Remedy (M1 + M2):** M1 grounds historical FX/weather/obtainable public mandi series and tracks honest `data_source` provenance (`whatsapp_direct`, `live_api_verified`, `historical_api_grounded`, `regime_backfill`); M2 separates real-data walk-forward evaluation (`n_eval_real`) from backfill and computes true rolling out-of-sample conformal coverage and `confidence_tier` (`Low` | `Moderate` | `High`).

### Q3. How do we refresh "Calibrated Forecast Ladder (Combine Paddy (Western UP))" and other app data so it stays refreshed?
- **V1 Behavior:** Only manual WhatsApp text pasting (`POST /api/ingest-whatsapp`) updated `paddy_quotes`, `rice_quotes`, `daily_master_series`, and triggered `force_retrain=True`. `POST /api/sync-live` updated RAM-only `_CACHED_LIVE_FEEDS`, passed `force_retrain=False`, persisted nothing to SQLite, and failed on macOS SSL without `certifi`. Furthermore, `2026-11-27` / `2026-11-01` date ceilings froze `end_date`, `today_d`, and arbitrage SQL queries.
- **V2 Refresh Architecture (M1):**
  1. **Resilient SSL & Multi-Tier Live Connectors (`backend/live_sources.py`):** Pure-stdlib CA bundle resolution (`certifi` if present -> valid `SSL_CERT_FILE` -> `/etc/ssl/cert.pem` -> `/etc/ssl/certs/ca-certificates.crt` -> `/etc/pki/tls/certs/ca-bundle.crt`, always `CERT_REQUIRED`) + concurrent 4-source polling (FX, Weather, Public Mandi, SNTC).
  2. **SQLite Persistence & Contiguous Daily Calendar Fill (`backend/database.py`):** `POST /api/sync-live` and TTL-triggered `GET /api/intelligence` persist newly fetched quotes via `persist_live_market_updates()`, bridge any multi-day calendar gaps via `ensure_contiguous_daily_master_series()` (preserving `idx - 7` / `idx - 21` lag integrity), deduplicate WhatsApp drops via SHA-256 `ingested_messages`, and trigger `force_retrain=True` whenever `data_changed` is true.
  3. **Dynamic Date Ceilings:** All hardcoded `2026-11-27` and `2026-11-01` ceilings removed across `historical_scraper.py`, `parser.py`, `server.py`, and `forecaster.py` arbitrage lookback.
  4. **Ephemeral Container Note:** Cloud Run container storage resets on scale-to-zero/redeploy, so periodic seed refreshes (`refresh_seed_archive()` -> `data/seed_market_data.json.gz`) keep cold-start baselines current while live API + WhatsApp drops keep active instances updated.

---

## 2. 16-Platform External Domain Landscape Matrix

| # | Platform / Tool | Category & Primary Users | What It Offers | Pricing & Access | Strengths | Concrete Gaps for `Paddy Rice Mill Private Limited` |
|---|---|---|---|---|---|---|
| 1 | **Agmarknet** (`agmarknet.gov.in`) | Govt. of India (DMI) official APMC portal; farmers, policymakers | Daily/historical min, max, modal prices & arrivals across 2,700+ APMCs | Free web portal (ASP.NET postbacks; no clean public REST JSON API) | Covers major UP mandis (Khair, Aligarh, Hathras, Bulandshahr, Mainpuri, Bareilly, Saharanpur) | Collapses 1121/1718/1509 into generic `Paddy(Dhan)(Basmati)` or `FAQ`; **zero Combine vs. Hath split**; no moisture %; 1–3d lag; no Sella/Golden Sella ex-mill prices |
| 2 | **UPAg** (`upag.gov.in`) | Ministry of Agriculture unified analytics portal | Consolidates Agmarknet, e-NAM, production & trade dashboards | Free web portal (internal portal APIs, no documented public REST key) | Clean national/state price & arrival aggregation | Macro/state reporting only; lacks mill-gate freight, mandi tax, Combine-paddy basis, and parboiling conversion economics |
| 3 | **data.gov.in (OGD API)** (`api.data.gov.in`) | Open Government Data API wrapping Agmarknet | Programmatic JSON/CSV for daily (`9ef84268-...`) & historical (`35985678-...`) APMC records | Free registration + `DATA_GOV_API_KEY`; ~10,000 req/day, paginated | Reliable machine-readable JSON filtered by `state`, `district`, `market`, `variety` | Inherits Agmarknet's gaps: missing Combine vs. Hath distinction, missing moisture/driage, sparse intraday updates, zero rice/by-product quotes |
| 4 | **CEDA Agri Market Portal** (`agmarknet.ceda.ashoka.edu.in`) | Academic (Ashoka Univ.) cleansed Agmarknet API | Deduplicated historical APMC prices & arrivals (2000–present), Swagger UI | Free email-OTP key; **STRICT NON-COMMERCIAL USE ONLY** | Solves messy Agmarknet market/commodity naming; deep 20+ year archive | **Commercial ToS exclusion**: cannot be embedded as a commercial runtime feed for a Pvt. Ltd. rice mill app; periodic (not intraday) refresh; no milling/export metrics |
| 5 | **e-NAM** (`enam.gov.in`) | Govt. electronic APMC auction platform | Auction min/max/modal rates, arrival & traded volumes (`Ajax_ctrl/trade_data_list`) | Free web portal; internal AJAX relies on cookies/CSRF/WAF | Captures actual electronic lot auction realizations where APMCs are active | Thin Western UP private/arthiya Basmati Combine liquidity; fragile unauthenticated scraping; no variety-grade milling breakdown |
| 6 | **NCDEX** (`ncdex.com`) | Regulated commodity derivatives exchange | `PADYPB1121` contract (Pusa 1121, 10 MT, 13% moisture basis, max 14%, >=8.30mm) & spot polling | Delayed web quotes free; live feed via broker/exchange license | Standardized quality specs (13% moisture, 1% FM); Basmati 1121 excluded from SEBI non-basmati suspension (through Mar 2027) | **Covers 1121 only** (no 1718 or 1509, no Western UP Combine mill-gate basis); constrained derivatives liquidity; no Sella/Golden Sella contracts |
| 7 | **SNTC Group** (`sntcgroup.com` / App) | Specialized B2B Basmati & non-Basmati rice trading network | Ex-mill & FOB/CIF quotes (1121, 1718, 1509 across Steam, Sella, Golden Sella), cooking specs | Free app; **granular live price tables & trends gated behind login** | Closest Indian benchmark for finished Sella & Golden Sella ex-mill pricing | **Login-gated** (no public JSON feed); focuses on finished-rice brokerage rather than paddy-to-rice crush P&L, UP mandi arbitrage, or CC carry |
| 8 | **AgriWatch** (`agriwatch.com`) | Institutional agri-research (IASL) | Multi-mandi spot/arrivals, fundamental S&D balance sheets, crop surveys, forecasts | High-cost B2B enterprise subscription | Human-verified Basmati S&D research and market commentary | High recurring cost for single/dual-plant mills; static PDF/table reports instead of live unit-economics calculators |
| 9 | **CommodityOnline / Mandi Bhav / KisanSuvidha / AgriCentral** | Consumer apps & web price aggregators | Daily APMC spot prices, local weather, farmer listings | Free (ad-supported) | Easy mobile lookup across states/districts | Farmer-centric; no Combine vs. Hath basis, no freight/mandi-shulk/bardana landed parity, no boiler recovery or export FOB parity |
| 10 | **Bijak** (`bijak.in`) | B2B agri-trade marketplace; *arthiyas* & loaders | Counterparty ratings, trader directory, trade ledger/credit | Transaction/platform fees | Trust and payment discovery across fragmented mandis | Strongest in perishables/general grains; zero Basmati price forecasting, parboiling P&L, or Mundra FOB parity |
| 11 | **Arya.ag** (`arya.ag`) | Post-harvest grain warehousing & pledge finance | Scientific godown network, warehouse receipt loans, quality assaying | Storage & lending spreads | Solves distress selling and collateralized grain financing | Operational storage/lending platform, not a daily Combine procurement arbitrage or Sella/Golden Sella crush optimizer |
| 12 | **DeHaat** (`agrevolution.in`) | Full-stack farmer aggregation & advisory | Farm inputs, crop advisory, farm-gate collection | Input/procurement margins | Strong farm-level traceability | Upstream farmer aggregation; does not model Sortex recovery, boiler spreads, or Gulf pre-Ramadan export windows |
| 13 | **Krishi Network** (`krishinetwork.com`) | Rural farmer Q&A & social app | Agronomy Q&A, local weather, community mandi rate sharing | Free (ad/partner funded) | Accessible rural farmer community | Unsuitable for commercial rice-mill procurement, hedging, or export pricing |
| 14 | **Indian Rice Mill ERPs** (*Marg, Logic, KisanERP, MILL360, Samadhan*) | Mill accounting & plant-floor ERP software | Weighbridge capture, moisture *katoti* billing, *bardana* ledgers, CMR outturn, GST/e-way bills | Commercial SaaS / on-prem licenses | Essential for historical accounting, tax compliance, and weighbridge control | **Backward-looking ledgers only**: no external mandi spatial arbitrage, no conformal price forecasting, no forward crush/CC hold-vs-sell decisioning |
| 15 | **APEDA** (`agriexchange.apeda.gov.in`) | Govt. Basmati export promotion authority | Monthly/annual Basmati export volumes & USD/INR values by country (~6.52 MMT / $5.67B) | Free public portal / Excel downloads | Authoritative macro export demand & policy tracking (Saudi, Iran, Iraq, UAE, Yemen, US) | Monthly customs lag (not daily FOB/Ex-Mill prices); no paddy-to-rice conversion economics |
| 16 | **USDA FAS & FAO** (`apps.fas.usda.gov`, `fao.org`) | Global grain statistical agencies | Monthly global Rice PSD balance sheets + FAO All Rice / Indica / Japonica indices | Free (USDA API needs free `api.data.gov` key) | Macro global supply/demand and competing-origin backdrop | **Zero Basmati granularity** (bundles Indian rice into macro/Indica totals; monthly cadence cannot price 1718/1121/1509 spreads) |

---

## 3. Concrete Gap Analysis for `Paddy Rice Mill Private Limited`

Off-the-shelf portals, farmer apps, and mill ERPs leave six daily commercial blind spots for a Western UP parboiling & Sortex mill:

1. **Combine vs. Hath Basis Separation:** Western UP *mandis* trade both hand-harvested (*Hath*, lower moisture, cleaner threshing, +₹280–360/qtl) and Combine-harvested paddy in the same session. Generic Agmarknet feeds merge them into one modal figure; buying Combine lots at Hath-distorted quotes destroys mill crush margin.
2. **True Dry-Basis Landed Parity (Moisture *Katoti* + *Bardana* + Freight + Mandi Tax):** Raw mandi boli quotes exclude UP Mandi Shulk + *arthiya* commission (~3.5% in UP vs. 4.0% in HR/PB), 25-ton truck freight + *hamali*, gunny/PP *bardana* (₹35–60/qtl equivalent), and moisture *katoti* above the 14% FAQ standard (e.g., 16.5% wet arrival carries ~2.5% weight/driage loss plus extra dryer fuel).
3. **Sella vs. Golden Sella Boiler Line Optimization:** A mill's steam/parboiling line must decide daily whether to run White/Creamy Sella or Golden Sella across `1718`, `1121`, and `1509`, accounting for Head Rice + Tibar/Dubar/Mogra + Bran (*Chokar*) + Husk (*Phoos*), Sortex rejection %, and differential processing cost.
4. **Reverse Mundra FOB "Max Safe Paddy Bid":** Export desks quote Gulf/Red Sea buyers in USD/MT FOB Mundra. Without live USD/INR + port container haulage (~₹520/qtl) + milling yield inversion, buyers overbid paddy at morning mandi auctions when export parity doesn't support it.
5. **Bank CC (10.5% p.a.) Hold-vs-Mill Carry Calculus:** Holding paddy or finished rice on Cash Credit working capital costs ~10.5% p.a. plus godown storage/shrinkage. Holding for a 60D seasonal rally only makes sense when expected appreciation exceeds carry + storage edge.
6. **Honest Out-of-Sample Uncertainty:** Point forecasts without real out-of-sample RMSE skill vs. Naive Random Walk and honest empirical conformal coverage mislead mill owners into oversized speculative positions.

---

## 4. Feature-to-Business-Decision Traceability Table

| Capability (Milestone) | Upstream Gap Addressed | Mill-Floor Business Decision Enabled | UI Placement (Zero Clutter) |
|---|---|---|---|
| **Resilient Multi-Tier Live Sync & Visible Provenance (M1)** | Silent SSL failures, frozen `2026-11-27` clock, RAM-only sync | Trust morning FX, 7D Western UP harvest rain alert, and mandi timestamps before dispatching trucks | Compact status strip + per-feed `Live` / `Cached` badge & timestamp |
| **Expanded Western UP `MANDI_DIRECTORY` & Multi-Format WhatsApp Parser (M1)** | Missing Mainpuri, Saharanpur, Shamli, Muzaffarnagar, Meerut, Pilibhit; 12h-only parser | Capture regional Combine pockets across all major Western UP clusters from Android/iOS broker exports | Mandi Arbitrage table & WhatsApp modal |
| **Grounded 2023–Present FX/Weather/Mandi Series + Dedup + Gap Fill (M1)** | 95.4% synthetic cosine backfill; duplicate paste inflation; lag misalignment on gaps | Train models on real macro FX/weather history with contiguous daily alignment | Forecast Cockpit provenance tag & DB lakehouse |
| **Honest Walk-Forward OOS Evaluation & Conformal Calibration (M2)** | In-sample coverage tautology (83.3%) & negative skill painted green | Size procurement & godown holds conservatively using real `n_eval_real`, `skill_vs_naive_pct`, and `confidence_tier` | Forecast Ladder & Honest Backtest Scorecard |
| **Moisture *Katoti* + *Bardana* Arbitrage & Reverse FOB Max Safe Paddy Bid (M2/M3)** | Raw mandi quotes hide moisture driage & export ceiling | Rank true dry-basis landed cost per mandi and enforce hard buying caps from target FOB $/MT | Inline toggles in Arbitrage & Crush Simulator + 3-line Morning Brief |

---

## 5. Tier 1 / Tier 2 / Tier 3 Live Sourcing & Governance Contract

### Tiered Fallback Hierarchy
1. **Tier 1 — Zero-Key Always-On Macro & Agro-Weather Feeds (`backend/live_sources.py`):**
   - **USD/INR Spot & History:** `open.er-api.com/v6/latest/USD` (live primary; commercial use permitted with attribution & caching) + `api.frankfurter.app` (ECB historical 2023–present backfill + live fallback; weekend/holiday omissions forward-filled across daily calendar dates).
   - **Western UP Agro-Weather (Aligarh `27.8974°N, 78.0880°E`):** `api.open-meteo.com/v1/forecast` (`past_days=5&forecast_days=7`) + `archive-api.open-meteo.com/v1/archive` (ERA5 reanalysis capped at `today - 5 days` due to reanalysis lag, bridged via `forecast?past_days=5`).
2. **Tier 2 — Public Indian Mandi Feeds (Optional Key + Best-Effort Fallback):**
   - **`data.gov.in` Agmarknet OGD API:** Daily (`9ef84268-d588-465a-a308-a864a43d0070`) & historical (`35985678-0d79-46b4-9ed6-6f13308a1d24`) activated when `DATA_GOV_API_KEY` is present in environment variables (never hardcoded or committed to git). Strictly filters UP Basmati varieties (`\b(1718|1121|1509)\b`).
   - **Zero-Key Public Probe Fallback:** Best-effort HTML table parse from `commodityonline.com/mandiprices/paddy-dhan-basmati/uttar-pradesh` and/or NCDEX `PADYPB1121` public spot when reachable; degrades cleanly to `"unavailable"` / `"cached_fallback"` with explicit `error` reason when blocked or key-missing.
3. **Tier 3 — Domain-Exclusive High-Frequency Signal:**
   - **WhatsApp Broker / Arthiya Stream (`backend/parser.py`):** Remains the primary source for Combine vs. Hath parity, bag arrivals, and confirmed Ex-Mill Sella / Golden Sella KETT deals; deduplicated via SHA-256 `ingested_messages`.
   - **SNTC Portal (`sntcgroup.com/live-prices`):** Structured HTML parser extracts `(variety, grade, price)` only when publicly rendered; never overrides benchmarks with unverified regex counts when tables are login-gated.

### Licensing, Commercial ToS & Privacy Guardrails
- **CEDA Ashoka Exclusion:** Excluded from production runtime dependencies due to CEDA's strict non-commercial license.
- **Open-Meteo Commercial Notice:** Open-Meteo's free public API specifies non-commercial terms (`CC BY 4.0`). Commercial SaaS/production deployments of `Paddy Rice Mill Private Limited` should configure Open-Meteo's commercial customer plan (`customer-api.open-meteo.com` / API key) or swap to an IMD/commercial weather feed if operated as an external commercial service.
- **Secrets & Raw PII Hygiene:** `DATA_GOV_API_KEY` is read strictly from `os.environ`; `.env` and `data/raw/` unredacted WhatsApp exports are excluded via `.gitignore` / `.dockerignore` and never copied into tracked repository files or `data/seed_market_data.json.gz`.
- **Mandatory Provenance Contract:** Every source in `live_feeds.sources` (`fx`, `weather`, `mandi_public`, `sntc`, `whatsapp_local`) emits `{status, synced_at, as_of_date, detail, error, records_count}` — errors are never swallowed silently.
