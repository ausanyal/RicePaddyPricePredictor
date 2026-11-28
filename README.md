# DhanyaQuant UP — New User Guide & Walkthrough

**Live Web App:** [https://ricepaddypricepredictor-iuhznqnbua-el.a.run.app](https://ricepaddypricepredictor-iuhznqnbua-el.a.run.app)

**What this app does in plain English:**  
If you run a Basmati rice mill in Western Uttar Pradesh, your profit comes down to four daily questions:
1. **Where should I buy paddy today** so my landed cost at the mill gate is the lowest?
2. **Are paddy and rice prices going up or down** over the next 7 to 90 days?
3. **Should my boilers make White/Creamy Sella or Golden Sella** right now?
4. **Should I hold the bags sitting in my godown, or sell/mill them** before bank Cash Credit (CC) interest eats my profit?

Instead of scrolling through dozens of WhatsApp messages and doing mental math, **DhanyaQuant UP** puts all four answers on one clean screen for **Pusa Basmati 1718, 1121, and 1509** (Combine-harvested Paddy, Creamy Sella Rice, and Golden Sella Rice).

---

## Step 1: Your 60-Second Morning Check (Main Screen)

When you open the app, start from the top and read downward — it is designed so you can get your daily game plan in under a minute:

![Main Overview, Executive Morning Brief, and Price Forecast Fan](docs/screenshots/01-overview-and-forecast.png)

### How to read the top of the screen
1. **Set Your Mill Gate Location (Top Right Dropdown):**  
   Pick the belt closest to your factory (*Aligarh / Khair / Hathras*, *Ghaziabad / Hapur / Bulandshahr*, *Mathura / Kosi Kalan*, or *Bareilly / Sambhal*). Every truck distance and delivery cost in the app immediately adjusts to your mill gate.
2. **Top Live Strip & Freshness Badges:**  
   - **USD / INR Export FX:** Shows today's Dollar-to-Rupee rate. A weaker Rupee helps Indian rice exporters pay higher rupee prices.
   - **Ramadan Countdown:** Middle East buyers stock up heavily 45–90 days before Ramadan — a key seasonal demand boost.
   - **Western UP 7D Weather:** Tells you if rain is coming (rain slows mandi arrivals and raises grain moisture).
   - **Colored Source Pills (`Live` / `Cached` / `Fallback`):** Shows exactly when each data feed was last updated so you never trade on mystery numbers.
3. **Executive Morning Brief (The 3-Line Summary Box):**  
   Plain-English summary of your three biggest moves today:
   - **1. Procurement:** Which mandi currently gives you the cheapest paddy delivered to your gate, plus the **Max Safe Paddy Bid** (the highest paddy price you can safely pay and still break even on Mundra port exports).
   - **2. Milling:** Which rice line (**Golden Sella** vs. **Creamy Sella**) earns more profit per quintal today.
   - **3. Working Capital:** Whether holding stock beats your bank interest cost.
4. **Pick Your Crop Variety (`1718`, `1121`, or `1509` Cards):**  
   Click any of the three big cards to focus the whole app on **Pusa Basmati 1718**, **1121**, or **1509**. Each card shows today's spot price alongside the predicted 30-day price (`green` = expected rise, `red` = expected dip).

---

## Step 2: Reading the Price Forecast Chart & Ladder (`Pulse & Mandi` Tab)

In the first tab (**`Pulse & Mandi`**), you can switch between **`Combine Paddy`**, **`Creamy / White Sella`**, and **`Golden Sella`** using the buttons at the top right of the chart:

- **Blue Line (`Historical Spot`):** Past market prices (with faint blue bars along the bottom showing how many bags arrived in UP mandis each day).
- **Dashed Grey Line (`HR/Narela Bellwether`):** Prices in Haryana and Delhi (Narela). Moves in Karnal/Narela often show up in Western UP mandis 1 to 3 days later.
- **Solid Gold Line (`Ensemble P50`):** Our middle, most likely price forecast for the next 90 days.
- **Shaded Gold Fan (`P10–P90 Conformal`):** Think of this as the **safety range**:
  - **`P10 Bear` (Bottom edge):** Cautious downside price if arrivals surge or buyers slow down.
  - **`P50 Base` (Middle line):** Expected target price.
  - **`P90 Bull` (Top edge):** Upside price if export orders jump.
- **Calibrated Forecast Ladder (Top Right Table):** Gives you the exact rupee numbers for **+7 days, +14 days, +30 days, +60 days, and +90 days** without needing to hover on the chart.
- **30-Day Causal Driver Attribution (Bottom Right Bars):** Explains *why* the model expects prices to rise or fall in plain `₹/quintal` bars (for example: `+₹68/qtl` from Rupee/exporter activity, `+₹50/qtl` from Haryana/Narela price gap).
- **Action Box & Confidence Badge (Below the Chart):** Gives a direct suggestion (like `ACCUMULATE PADDY NOW`) and an **honest Confidence Tier (`Low` / `Moderate` / `High`)** based on real past accuracy — never false certainty.

---

## Step 3: Finding the Cheapest Mandi to Buy Paddy (`Pulse & Mandi` — Scroll Down)

Scroll down inside **`Pulse & Mandi`** to see the **Western UP Mandi Landed-Cost Arbitrage** table:

![Western UP Mandi Landed-Cost Arbitrage Table](docs/screenshots/02-mandi-arbitrage.png)

### Why this table saves money
A mandi with a lower raw auction price can actually end up **more expensive** once you pay truck freight from 200 km away. This table does the full landed math for you:

- **`Combine Modal`:** Today's raw mandi price for Combine-harvested paddy (`₹/quintal`, where 1 quintal = 100 kg). *(If a mandi only reported hand-harvested `Hath` paddy that day, the app adjusts it by the normal Hath-to-Combine price gap and clearly labels it `Hath -> Combine Spread Parity`.)*
- **Full Upper + Lower Doab Coverage:** Tracks core Upper Doab hubs (*Aligarh, Khair, Bulandshahr, Jahangirabad, Hathras, Mathura, Etah*) alongside often-cheaper Lower Doab & Bundelkhand procurement pockets (*Bharthana, Etawah, Auraiya / Bidhuna, Chhibramau, Kasganj, Mainpuri, Moth, Chirgaon, Jalaun*) using both WhatsApp broker dispatches and live UP APMC auction feeds.
- **`Dist & Freight`:** Road distance to your selected mill gate and estimated truck + loading (*hamali*) cost per quintal.
- **`Dry-Basis Katoti` & `Bardana` Controls (Above the Table):**  
  - Turn on **`Dry-Basis Katoti`** and enter arriving **`Moisture %`** (above the standard 14% dry benchmark) plus **`Bardana ₹/Qtl`** (gunny bag cost) to see your true dry-grain cost.
  - Tick **`Western UP Only`** to hide outside benchmark mandis (like Karnal, Narela, or Bundi), or type any town name in the search box.
- **`Landed Mill Gate` & `Procurement Signal`:** Look for green **`STRONG BUY POCKET`** rows — these are mandis where paddy arrives at your factory gate noticeably cheaper than the Western UP average (`vs. UP Avg` in green).

---

## Step 4: Choosing Creamy Sella vs. Golden Sella (`Crush & Export` Tab)

Click the second tab (**`Crush & Export`**) before deciding how to run your soaking tanks and boilers:

![Crush & Export — Boiler Line Profit Optimizer](docs/screenshots/03-crush-and-export.png)

### How to use the calculator
1. **Adjust Your Mill's Numbers (Left Box):**  
   Type in the paddy price you are paying, choose whether you plan to sell immediately (**`Spot`**) or in **`30D` / `60D`** (which uses our predicted future rice price), and tweak moisture %, UP Mandi fee (`2.0%`), Arthiya commission (`1.5%`), Bank CC interest (`10.5%`), or your mill's Head Rice recovery %. *(Click `▸ By-Product Rates, Sortex Rejection & Mundra FOB Parity Overrides` at the bottom if you also want to customize Rice Bran, Husk, broken grain rates, or port logistics.)*
2. **Compare the Two Boiler Cards (Middle & Right):**  
   Every 100 kg of paddy produces whole grains (**Head Rice**) plus broken grains (**Tibar, Dubar, Mogra**), **Rice Bran**, and **Husk**. The app adds up every rupee of output, subtracts all buying, boiling, Sortex, bag, and interest costs, and highlights the **`OPTIMAL LINE`** in green:
   - **`+₹ / Qtl Paddy`:** Your net profit on every quintal of paddy milled.
   - **`Batch Profit on 1,000 Qtl (100 MT)`:** Your total profit in **`₹ Lakhs`** on a 100-ton batch.
   - **`Breakeven Ex-Mill Rice Floor`:** The minimum rice price you must sell at to avoid losing money.
   - **`Max Safe Paddy Bid` (Top Pill):** Works backward from current Mundra port export prices (`$/MT`) to tell you the maximum paddy rate you can afford in the mandi while keeping your target margin.

---

## Step 5: Tracking Stocked Bags & Bank Interest (`Godown & Carry` Tab)

Click the third tab (**`Godown & Carry`**) to manage the paddy and rice stacks sitting in your warehouse:

![Godown Stack Tracker & Bank CC Carry Optimizer](docs/screenshots/04-godown-and-carry.png)

- **Why this matters:** Most mills buy paddy using a Bank Cash Credit (CC) limit at ~`10.5%` annual interest plus godown storage cost. Every day a stack sits unsold, bank interest quietly eats into your margin.
- **How to read each row:**
  - **`Buy Rate` + `Accrued Carry`:** What you originally paid per quintal, plus the bank interest and storage cost accumulated since your purchase date.
  - **`Spot MTM` & `Net P&L (₹ Lakh)`:** What that stack is worth in today's market and your current profit or loss in Lakhs after interest.
  - **`60D Forecast Edge` & `Action Signal`:** Compares our predicted 60-day price change against the *next* 60 days of bank interest:
    - If future price gains beat bank interest, you'll see **`HOLD FOR 60D RALLY`**.
    - If bank interest will cost more than the price is expected to rise, you'll see **`MILL INTO GOLDEN SELLA`** (for paddy) or **`LIQUIDATE & ROTATE CC`** (for finished rice).
- Click **`+ Add Godown Stack`** anytime to log a new lot (or `✕` to remove a sold lot). Your godown stacks are saved permanently in Cloud Storage across sessions and app updates.

---

## Step 6: Viewing Exporter Deals & Past Forecast Accuracy (`Deals & Model Audit` Tab)

Click the fourth tab (**`Deals & Model Audit`**) for market proof and model transparency:

![Confirmed Exporter Deals and Out-of-Sample Model Backtest](docs/screenshots/05-deals-and-audit.png)

- **Left Side — Confirmed Exporter Rice Deals (`KE VYAPAR HUYE`):**  
  Shows real reported mill-to-exporter trades, delivery lines, named export houses (such as *Supple Tek*, *Chamanlal Setia*, *GRM*, *KRBL*), and optical whiteness (**KETT**) specs so you can see what big buyers are actually paying before negotiating with a broker.
- **Right Side — Out-of-Sample Model Backtest Audit:**  
  Shows how closely our 14-day predictions matched real market prices on past unseen days (`14D MAPE` = average percentage error; `P10–P90 Cov.` = how often actual prices landed safely inside our shaded gold forecast band), alongside key currency and government export policy events.

---

## Step 7: Keeping Data Fresh (Auto-Sync, WhatsApp Screenshots & Messages)

The app stays updated automatically and lets you feed intra-day WhatsApp rates in seconds:

1. **Automatic Web, APMC Mandi & Weather Refresh:**  
   Whenever you open the page (every 20 minutes automatically) — or click **`↻ Sync Web & Weather`** in the top bar — the app pulls fresh USD/INR exchange rates, Western UP 7-day weather forecasts, and live UP APMC Basmati auction updates (including *Bharthana*, *Etawah*, *Auraiya*, *Mainpuri*, and *Bulandshahr* sub-mandis), then refreshes your landed-cost and forecast tables.
2. **Instant WhatsApp Ingestion (`+ Ingest WhatsApp Mandi SMS`):**  
   Intra-day mandi *boli* and exporter deals hit WhatsApp hours before public websites update. Click the gold **`+ Ingest WhatsApp Mandi SMS`** button at the top right and use whichever method is easiest on your phone or laptop:

![Live WhatsApp Screenshot & SMS Ingest Modal](docs/screenshots/06-whatsapp-ingest-modal.png)

   - **Option A — Upload or Paste Screenshots (`📸 Drop / Tap` or `⌘V` / `Ctrl+V`):** Select up to **10 WhatsApp screenshots** straight from your phone gallery (or paste an image from your clipboard). The app automatically upscales and reads (`OCR`) every mandi, variety (`1718`, `1121`, `1509`), Combine/Hath rate, and bag arrival count.
   - **Option B — Copy-Paste Raw Forwarded Messages (No Formatting Needed):** Select 5–15 messages in WhatsApp, copy, and paste directly into the box — no `*asterisks*`, dates, or cleanup required (you can also upload a `.txt` chat export, or click **`Load Sample Western UP Live SMS`** to test it).
   - **Option C — Phone "Share to App" or Zero-Click Webhook:** Install the site to your mobile home screen to share WhatsApp text straight into the app, or point a WhatsApp forwarder bot (Twilio / WATI / Meta) at `POST /api/webhook/whatsapp` for hands-free background updates.

> **Saved Permanently (No Re-Entry Needed):** Once you ingest screenshots or messages in the app, they are deduplicated and stored permanently in Google Cloud Storage — they stay active for everyone using the app even after the server idles or updates.

---

## Quick Glossary of Rice-Mill Terms

| Term in App | Plain-English Meaning |
| :--- | :--- |
| **Quintal (`Qtl`)** | `100 kg` (`10 Quintals = 1 Metric Ton`). Standard Indian wholesale unit for paddy and rice. |
| **Combine vs. Hath Paddy** | **Combine** paddy is harvested by machine (faster, slightly higher moisture, cheaper); **Hath** is hand-harvested/threshed (cleaner, commands a ₹300+ premium). |
| **Creamy Sella vs. Golden Sella** | Parboiled Basmati rice: paddy is soaked, steamed, and dried before milling so grains stay strong and don't break when cooked. **Creamy/White Sella** has a light ivory color; **Golden Sella** is steamed longer for a golden tint popular in Gulf/Saudi export markets. |
| **Head Rice vs. Brokens** | **Head Rice** is unbroken full-length Basmati grain (highest value). Shorter broken pieces sorted out during milling are graded by length as **Tibar**, **Dubar**, and **Mogra**. |
| **Katoti & Bardana** | **Katoti** is the weight/price deduction for excess moisture above dry standard (~14%); **Bardana** is the cost of jute/PP packing bags. |
| **Mundra FOB Parity** | Export price in US Dollars per Metric Ton loaded on a ship at Mundra Port (Gujarat), converted back into an equivalent Western UP factory-gate rupee price. |
| **Bank CC Carry** | Daily interest cost on the mill's bank Cash Credit working-capital loan plus warehouse storage while holding inventory. |

---

## Running Locally & Running Tests (For Developers)

No external Node/npm build or third-party packages are required — runs out of the box with Python 3:

```bash
# Start local server at http://127.0.0.1:8765
python3 -m backend.server 8765

# Run the automated unit & E2E test suite
python3 -m unittest discover -s tests -v
```

For deep competitive benchmarking across 16 Indian & global agricultural platforms (`Agmarknet`, `SNTC`, `NCDEX`, `AgriWatch`, `APEDA`, etc.), see [docs/DOMAIN_AUDIT.md](docs/DOMAIN_AUDIT.md).
