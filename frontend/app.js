/**
 * DhanyaQuant UP — Basmati Paddy, Creamy Sella & Golden Sella Intelligence Client
 * Zero-dependency modern ES module with Retina Canvas charting, Conformal Fan rendering,
 * Live Crush Simulation, Mandi Landed-Cost Arbitrage, and Real-Time WhatsApp NLP Ingestion.
 */

const VARIETY_META = {
  "1718": {
    title: "Pusa Basmati 1718",
    subtitle: "BLB-Resistant Flagship · Extra-Long 8.35mm",
  },
  "1121": {
    title: "Pusa Basmati 1121",
    subtitle: "Global Export Benchmark · Max Elongation",
  },
  "1509": {
    title: "Pusa Basmati 1509",
    subtitle: "Early Kharif High-Velocity Sella Line",
  },
};

const ASSET_NAMES = {
  paddy_combine_up: "Combine Paddy (Western UP)",
  rice_sella_up: "Creamy / White Sella Rice",
  rice_golden_sella_up: "Golden Sella Rice",
};

const state = {
  snapshot: null,
  cluster: "aligarh",
  variety: "1718",
  asset: "paddy_combine_up",
  historyDays: 90,
  upOnly: false,
  mandiSearch: "",
  mandiSortKey: "landed_mill_gate_qtl",
  mandiSortAsc: true,
  chartGeometry: null,
};

function esc(val) {
  return String(val ?? "")
    .replaceAll("&", "&amp;")
    .replaceAll("<", "&lt;")
    .replaceAll(">", "&gt;")
    .replaceAll('"', "&quot;")
    .replaceAll("'", "&#39;");
}

function fmtInr(num, decimals = 0) {
  if (num === null || num === undefined || Number.isNaN(Number(num))) return "—";
  return "₹" + Number(num).toLocaleString("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  });
}

function fmtSignedInr(num, decimals = 0) {
  const n = Number(num || 0);
  const sign = n >= 0 ? "+" : "-";
  return `${sign}₹${Math.abs(n).toLocaleString("en-IN", {
    minimumFractionDigits: decimals,
    maximumFractionDigits: decimals,
  })}`;
}

function fmtSignedPct(num) {
  const n = Number(num || 0);
  return `${n >= 0 ? "+" : ""}${n.toFixed(2)}%`;
}

function showToast(msg) {
  const el = document.getElementById("toastBanner");
  el.textContent = msg;
  el.hidden = false;
  clearTimeout(showToast._timer);
  showToast._timer = setTimeout(() => {
    el.hidden = true;
  }, 3800);
}

/* ---------- Data Fetching ---------- */

async function loadIntelligence(cluster = state.cluster) {
  const res = await fetch(`/api/intelligence?cluster=${encodeURIComponent(cluster)}`);
  if (!res.ok) throw new Error(`HTTP ${res.status}`);
  state.snapshot = await res.json();
  renderAll();
}

function renderAll() {
  if (!state.snapshot) return;
  renderTelemetry();
  renderVarietyMatrix();
  renderForecastCockpit();
  syncCrushDefaultsForVariety();
  runCrushSimulation();
  renderMandiArbitrage();
  renderGodownInventory();
  renderDealTapeAndBacktest();
}

/* ---------- 1. Telemetry & Executive Matrix ---------- */

function renderTelemetry() {
  const s = state.snapshot;
  const ds = s.dataset_summary;
  const lf = s.live_feeds || {};
  const fxVal = lf.fx?.usd_inr ?? s.varieties["1718"].export_netback.usd_inr;

  document.getElementById("telFx").textContent = `₹${Number(fxVal).toFixed(2)}`;
  document.getElementById("telRamadan").textContent = `${ds.days_to_ramadan_2027} Days`;

  if (lf.weather) {
    document.getElementById("telWeather").textContent =
      `${lf.weather.temp_max_c}°C / ${lf.weather.temp_min_c}°C · ${lf.weather.rain_next_7d_mm} mm Rain`;
    document.getElementById("telMoisture").textContent =
      lf.weather.rain_next_7d_mm >= 5 ? "Rain Alert: Watch Moisture" : "Dry Skies · FAQ 14.5–15.8%";
  }

  const totalQuotes = (ds.paddy_quotes_parsed || 0) + (ds.rice_quotes_parsed || 0);
  document.getElementById("telCorpus").textContent = `${totalQuotes.toLocaleString("en-IN")} Quotes`;
  document.getElementById("telMandis").textContent =
    `${ds.up_mandis_tracked} UP Mandis · ${ds.master_days.toLocaleString("en-IN")} Days`;
  document.getElementById("asOfDate").textContent = s.as_of_market_date;
}

function renderVarietyMatrix() {
  const grid = document.getElementById("varietyCardsGrid");
  const html = ["1718", "1121", "1509"].map((v) => {
    const vd = state.snapshot.varieties[v];
    const meta = VARIETY_META[v];
    const pF = vd.forecasts.paddy_combine_up;
    const sF = vd.forecasts.rice_sella_up;
    const gF = vd.forecasts.rice_golden_sella_up;
    const cr = vd.crush.forward_30d_buy_today;
    const selected = state.variety === v ? "selected" : "";

    const rows = [
      ["Combine Paddy", pF.spot_price, pF.horizons["30d"]],
      ["Creamy Sella", sF.spot_price, sF.horizons["30d"]],
      ["Golden Sella", gF.spot_price, gF.horizons["30d"]],
    ].map(([lbl, spot, h30]) => {
      const cls = h30.delta_pct >= 0 ? "delta-up" : "delta-down";
      return `
        <div class="var-metric-line tabular">
          <span>${esc(lbl)}</span>
          <strong>${fmtInr(spot)}</strong>
          <span class="${cls}">30D: ${fmtInr(h30.p50_base)} (${fmtSignedPct(h30.delta_pct)})</span>
        </div>
      `;
    }).join("");

    const bestNet = Math.max(cr.sella.net_margin_per_qtl_paddy, cr.golden_sella.net_margin_per_qtl_paddy);
    return `
      <button type="button" class="var-card ${selected}" data-select-variety="${v}">
        <div class="var-card-top">
          <div>
            <div class="var-name">${esc(meta.title)}</div>
            <div class="var-tag">${esc(meta.subtitle)}</div>
          </div>
          <span class="var-crush-pill tabular">${esc(cr.optimal_boiler_line)}: ${fmtSignedInr(bestNet)}/qtl</span>
        </div>
        <div class="var-metrics-rows">${rows}</div>
      </button>
    `;
  }).join("");

  grid.innerHTML = html;
  grid.querySelectorAll("[data-select-variety]").forEach((btn) => {
    btn.addEventListener("click", () => {
      state.variety = btn.dataset.selectVariety;
      renderAll();
    });
  });
}

/* ---------- 2. Primary Forecast Cockpit & High-DPI Canvas ---------- */

function renderForecastCockpit() {
  const vd = state.snapshot.varieties[state.variety];
  const f = vd.forecasts[state.asset];

  document.getElementById("chartEyebrow").textContent =
    `${VARIETY_META[state.variety].title.toUpperCase()} · WESTERN UP GI BELT`;
  document.getElementById("ladderAssetName").textContent = ASSET_NAMES[state.asset];
  document.getElementById("bellLegendWrap").style.display =
    state.asset === "paddy_combine_up" ? "inline-flex" : "none";

  // Verdict Banner
  document.getElementById("verdictBadge").textContent = f.recommendation.verdict;
  document.getElementById("verdictRationale").textContent = f.recommendation.rationale;

  // Horizon Table
  const tbody = document.getElementById("horizonTableBody");
  tbody.innerHTML = ["7d", "14d", "30d", "60d", "90d"].map((hk) => {
    const h = f.horizons[hk];
    const cls = h.delta_pct >= 0 ? "delta-up" : "delta-down";
    return `
      <tr>
        <td><strong>+${h.horizon_days}D</strong> <span style="color:var(--text-muted);font-size:0.7rem">(${esc(h.target_date.slice(5))})</span></td>
        <td class="num">${fmtInr(h.p10_bear)}</td>
        <td class="num"><strong>${fmtInr(h.p50_base)}</strong></td>
        <td class="num">${fmtInr(h.p90_bull)}</td>
        <td class="num ${cls}">${fmtSignedPct(h.delta_pct)}</td>
      </tr>
    `;
  }).join("");

  // 30D Causal Drivers Waterfall
  const driversEl = document.getElementById("driversList");
  const maxAbs = Math.max(25, ...f.drivers_30d.map((d) => Math.abs(d.impact_inr)));
  driversEl.innerHTML = f.drivers_30d.map((d) => {
    const pos = d.impact_inr >= 0;
    const pctW = Math.min(100, Math.round((Math.abs(d.impact_inr) / maxAbs) * 100));
    const color = pos ? "var(--bull)" : "var(--bear)";
    return `
      <div class="driver-row tabular">
        <div class="driver-top">
          <span>${esc(d.driver)}</span>
          <strong class="${pos ? "delta-up" : "delta-down"}">${fmtSignedInr(d.impact_inr, 0)}/qtl</strong>
        </div>
        <div class="driver-bar-track">
          <div class="driver-bar-fill" style="width:${pctW}%;background:${color}"></div>
        </div>
      </div>
    `;
  }).join("");

  drawForecastChart();
}

function drawForecastChart() {
  const canvas = document.getElementById("priceForecastCanvas");
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.clientWidth || 920;
  const cssH = Math.round(Math.min(410, Math.max(290, cssW * 0.42)));

  canvas.width = Math.round(cssW * dpr);
  canvas.height = Math.round(cssH * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);

  const isLight = document.documentElement.dataset.theme === "light";
  const gridCol = isLight ? "rgba(15,23,42,0.08)" : "rgba(148,163,184,0.12)";
  const txtCol = isLight ? "#475569" : "#94a3b8";
  const histCol = isLight ? "#0284c7" : "#38bdf8";
  const predCol = isLight ? "#d97706" : "#facc15";
  const fanFill = isLight ? "rgba(217,119,6,0.16)" : "rgba(250,204,21,0.18)";

  ctx.clearRect(0, 0, cssW, cssH);

  const vd = state.snapshot.varieties[state.variety];
  const fullHist = vd.history;
  const histSlice = fullHist.slice(-state.historyDays);
  const fCurve = vd.forecasts[state.asset].daily_forecast_curve;

  const pad = { top: 22, right: 62, bottom: 52, left: 16 };
  const plotW = cssW - pad.left - pad.right;
  const plotH = cssH - pad.top - pad.bottom - 36; // Reserve bottom 36px for UP Arrival Bags bars
  const volTop = pad.top + plotH + 8;
  const volH = 26;

  const totalN = histSlice.length + fCurve.length;
  const xAt = (idx) => pad.left + (idx / Math.max(1, totalN - 1)) * plotW;

  // Compute Y bounds
  const vals = [];
  histSlice.forEach((r) => {
    vals.push(Number(r[state.asset]));
    if (state.asset === "paddy_combine_up") vals.push(Number(r.paddy_bellwether));
  });
  fCurve.forEach((p) => {
    vals.push(p.p10, p.p90);
  });

  const rawMin = Math.min(...vals);
  const rawMax = Math.max(...vals);
  const margin = Math.max(80, (rawMax - rawMin) * 0.1);
  const yMin = Math.floor((rawMin - margin) / 50) * 50;
  const yMax = Math.ceil((rawMax + margin) / 50) * 50;
  const yAt = (v) => pad.top + (1 - (v - yMin) / Math.max(1, yMax - yMin)) * plotH;

  // Horizontal Grid & Right Y-Axis Price Labels
  ctx.font = "600 11px -apple-system, BlinkMacSystemFont, sans-serif";
  ctx.textAlign = "left";
  const ticks = 5;
  for (let i = 0; i <= ticks; i++) {
    const val = yMin + ((yMax - yMin) * i) / ticks;
    const y = yAt(val);
    ctx.strokeStyle = gridCol;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.moveTo(pad.left, y);
    ctx.lineTo(pad.left + plotW, y);
    ctx.stroke();

    ctx.fillStyle = txtCol;
    ctx.fillText(`₹${Math.round(val).toLocaleString("en-IN")}`, pad.left + plotW + 6, y + 4);
  }

  // Arrival Volume Sub-Track (Historical days)
  const maxBags = Math.max(50000, ...histSlice.map((r) => r.up_arrival_bags || 0));
  const barW = Math.max(1, plotW / totalN - 0.8);
  ctx.fillStyle = isLight ? "rgba(2,132,199,0.22)" : "rgba(56,189,248,0.22)";
  histSlice.forEach((r, idx) => {
    const bh = ((r.up_arrival_bags || 0) / maxBags) * volH;
    ctx.fillRect(xAt(idx) - barW / 2, volTop + (volH - bh), barW, bh);
  });

  // Optional Bellwether (Haryana / Narela) Dashed Line
  if (state.asset === "paddy_combine_up") {
    ctx.save();
    ctx.strokeStyle = isLight ? "rgba(100,116,139,0.65)" : "rgba(148,163,184,0.55)";
    ctx.lineWidth = 1.4;
    ctx.setLineDash([4, 4]);
    ctx.beginPath();
    histSlice.forEach((r, idx) => {
      const x = xAt(idx);
      const y = yAt(r.paddy_bellwether);
      if (idx === 0) ctx.moveTo(x, y);
      else ctx.lineTo(x, y);
    });
    ctx.stroke();
    ctx.restore();
  }

  // Historical Spot Line
  ctx.strokeStyle = histCol;
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  histSlice.forEach((r, idx) => {
    const x = xAt(idx);
    const y = yAt(r[state.asset]);
    if (idx === 0) ctx.moveTo(x, y);
    else ctx.lineTo(x, y);
  });
  ctx.stroke();

  // Conformal P10-P90 Shaded Fan
  const pivotIdx = histSlice.length - 1;
  const spotVal = Number(histSlice[pivotIdx][state.asset]);
  ctx.fillStyle = fanFill;
  ctx.beginPath();
  ctx.moveTo(xAt(pivotIdx), yAt(spotVal));
  fCurve.forEach((p, i) => {
    ctx.lineTo(xAt(pivotIdx + 1 + i), yAt(p.p90));
  });
  for (let i = fCurve.length - 1; i >= 0; i--) {
    ctx.lineTo(xAt(pivotIdx + 1 + i), yAt(fCurve[i].p10));
  }
  ctx.closePath();
  ctx.fill();

  // Forecast P50 Trajectory
  ctx.strokeStyle = predCol;
  ctx.lineWidth = 2.5;
  ctx.beginPath();
  ctx.moveTo(xAt(pivotIdx), yAt(spotVal));
  fCurve.forEach((p, i) => {
    ctx.lineTo(xAt(pivotIdx + 1 + i), yAt(p.p50));
  });
  ctx.stroke();

  // Vertical "TODAY" Divider
  const todayX = xAt(pivotIdx);
  ctx.save();
  ctx.strokeStyle = isLight ? "rgba(180,83,9,0.55)" : "rgba(250,204,21,0.55)";
  ctx.setLineDash([3, 3]);
  ctx.beginPath();
  ctx.moveTo(todayX, pad.top);
  ctx.lineTo(todayX, volTop + volH);
  ctx.stroke();
  ctx.restore();

  ctx.fillStyle = predCol;
  ctx.font = "700 10px -apple-system, BlinkMacSystemFont, sans-serif";
  ctx.textAlign = "center";
  ctx.fillText("TODAY", todayX, pad.top - 6);

  // Ramadan 2027 Pre-Buying Window Marker (~Day 45 ahead)
  if (fCurve.length >= 45) {
    const ramX = xAt(pivotIdx + 45);
    ctx.save();
    ctx.strokeStyle = "rgba(16,185,129,0.45)";
    ctx.setLineDash([2, 4]);
    ctx.beginPath();
    ctx.moveTo(ramX, pad.top);
    ctx.lineTo(ramX, pad.top + plotH);
    ctx.stroke();
    ctx.fillStyle = isLight ? "#059669" : "#10b981";
    ctx.fillText("PRE-RAMADAN PEAK", ramX, pad.top + 12);
    ctx.restore();
  }

  // X-Axis Date Ticks
  ctx.fillStyle = txtCol;
  ctx.font = "500 10.5px -apple-system, BlinkMacSystemFont, sans-serif";
  const xTickCount = 6;
  for (let t = 0; t <= xTickCount; t++) {
    const idx = Math.round((t / xTickCount) * (totalN - 1));
    const dateStr = idx <= pivotIdx
      ? histSlice[idx].date
      : fCurve[idx - pivotIdx - 1].date;
    ctx.textAlign = t === 0 ? "left" : (t === xTickCount ? "right" : "center");
    ctx.fillText(dateStr, xAt(idx), cssH - 8);
  }

  state.chartGeometry = {
    cssW, cssH, pad, plotW, totalN, pivotIdx, histSlice, fCurve, xAt, yAt,
  };
}

/* Interactive Chart Pointer Tooltip */
function bindChartHover() {
  const canvas = document.getElementById("priceForecastCanvas");
  const tip = document.getElementById("chartTooltip");

  canvas.addEventListener("pointermove", (ev) => {
    const g = state.chartGeometry;
    if (!g) return;
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    if (mx < g.pad.left || mx > g.pad.left + g.plotW) {
      tip.hidden = true;
      return;
    }
    const ratio = (mx - g.pad.left) / g.plotW;
    const idx = Math.min(g.totalN - 1, Math.max(0, Math.round(ratio * (g.totalN - 1))));

    if (idx <= g.pivotIdx) {
      const r = g.histSlice[idx];
      const val = r[state.asset];
      const bellHtml = state.asset === "paddy_combine_up"
        ? `<div>HR/Narela Parity: <strong>${fmtInr(r.paddy_bellwether)}</strong></div>`
        : "";
      tip.innerHTML = `
        <div style="color:var(--text-muted);font-weight:700">${esc(r.date)} · Historical</div>
        <div style="margin-top:3px">${esc(ASSET_NAMES[state.asset])}: <strong style="color:var(--cyan)">${fmtInr(val, 1)}</strong></div>
        ${bellHtml}
        <div>UP Arrivals: <strong>${Number(r.up_arrival_bags || 0).toLocaleString("en-IN")} bags</strong></div>
      `;
    } else {
      const p = g.fCurve[idx - g.pivotIdx - 1];
      tip.innerHTML = `
        <div style="color:var(--gold-bright);font-weight:700">${esc(p.date)} · +${p.day}D Forecast</div>
        <div style="margin-top:3px">P50 Base: <strong>${fmtInr(p.p50, 1)}</strong></div>
        <div>P10–P90 Band: <strong>${fmtInr(p.p10)} – ${fmtInr(p.p90)}</strong></div>
      `;
    }

    tip.hidden = false;
    const leftPos = Math.min(rect.width - 205, Math.max(10, mx + 14));
    tip.style.left = `${leftPos}px`;
    tip.style.top = "18px";
  });

  canvas.addEventListener("pointerleave", () => {
    tip.hidden = true;
  });
}

/* ---------- 3. Forward Crush & Sella vs Golden Sella Optimizer ---------- */

function syncCrushDefaultsForVariety() {
  const vd = state.snapshot.varieties[state.variety];
  const defs = vd.crush.default_params;
  document.getElementById("crushVarLabel").textContent = state.variety;
  document.getElementById("resetVarTag").textContent = state.variety;
  document.getElementById("inpPaddyPrice").value = Math.round(vd.forecasts.paddy_combine_up.spot_price);
  document.getElementById("inpMoisture").value = defs.moisture_arrival_pct;
  document.getElementById("inpSellaHead").value = defs.sella.head_rice_pct;
  document.getElementById("inpGoldenHead").value = defs.golden_sella.head_rice_pct;

  const nb = vd.export_netback;
  document.getElementById("mundraNetbackBadge").textContent =
    `Implied Mundra FOB Parity: Creamy Sella $${nb.implied_fob_mundra_sella_usd_mt}/MT · Golden Sella $${nb.implied_fob_mundra_golden_usd_mt}/MT (@ ₹${nb.usd_inr}/USD)`;
}

async function runCrushSimulation() {
  const vd = state.snapshot.varieties[state.variety];
  const horizonMode = document.getElementById("inpCrushHorizon").value;
  const paddyPrice = Number(document.getElementById("inpPaddyPrice").value || vd.forecasts.paddy_combine_up.spot_price);

  let sellaPrice = vd.forecasts.rice_sella_up.spot_price;
  let goldenPrice = vd.forecasts.rice_golden_sella_up.spot_price;
  let holdMonths = 0.25;

  if (horizonMode === "30d") {
    sellaPrice = vd.forecasts.rice_sella_up.horizons["30d"].p50_base;
    goldenPrice = vd.forecasts.rice_golden_sella_up.horizons["30d"].p50_base;
    holdMonths = 1.0;
  } else if (horizonMode === "60d") {
    sellaPrice = vd.forecasts.rice_sella_up.horizons["60d"].p50_base;
    goldenPrice = vd.forecasts.rice_golden_sella_up.horizons["60d"].p50_base;
    holdMonths = 2.0;
  }

  const overrides = {
    moisture_pct: Number(document.getElementById("inpMoisture").value || 15.8),
    mandi_tax_pct: Number(document.getElementById("inpMandiTax").value || 2.0),
    arthiya_pct: Number(document.getElementById("inpArthiya").value || 1.5),
    cc_interest_pa: Number(document.getElementById("inpCcRate").value || 10.5),
    sella_head_pct: Number(document.getElementById("inpSellaHead").value || 45.5),
    golden_sella_head_pct: Number(document.getElementById("inpGoldenHead").value || 46.8),
    hold_months: holdMonths,
  };

  const res = await fetch("/api/crush-simulate", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({
      variety: state.variety,
      paddy_price: paddyPrice,
      sella_price: sellaPrice,
      golden_price: goldenPrice,
      overrides,
    }),
  });
  if (!res.ok) return;
  const cr = await res.json();
  renderCrushCards(cr, horizonMode);
}

function renderCrushCards(cr, horizonMode) {
  const wrap = document.getElementById("crushComparisonCards");
  const horizonTag = horizonMode === "spot" ? "Spot Sale" : `Sell in ${horizonMode.toUpperCase()}`;

  wrap.innerHTML = ["sella", "golden_sella"].map((key) => {
    const m = cr[key];
    const isWin = cr.optimal_boiler_line === m.mode;
    const netPos = m.net_margin_per_qtl_paddy >= 0;
    return `
      <div class="boiler-card ${isWin ? "winner" : ""} tabular">
        <div class="boiler-head">
          <div>
            <div class="eyebrow">${esc(horizonTag)} · ${m.head_rice_yield_kg}% HEAD RICE</div>
            <h3 class="card-title">${esc(m.mode)}</h3>
          </div>
          ${isWin ? `<span class="winner-tag">OPTIMAL LINE (+${fmtInr(cr.boiler_advantage_inr_qtl)}/qtl)</span>` : ""}
        </div>

        <div>
          <div class="crush-big-num ${netPos ? "delta-up" : "delta-down"}">
            ${fmtSignedInr(m.net_margin_per_qtl_paddy, 1)} <span style="font-size:0.82rem;font-weight:600">/ Qtl Paddy (${fmtSignedPct(m.net_margin_pct)})</span>
          </div>
          <div style="font-size:0.78rem;color:var(--text-secondary);margin-top:2px">
            Batch Profit on 1,000 Qtl (100 MT): <strong>₹${m.profit_per_1000_qtl_lakh.toFixed(2)} Lakhs</strong>
          </div>
        </div>

        <div class="crush-breakdown">
          <div class="crush-line"><span>Expected Head Rice Sale Rate</span><strong>${fmtInr(m.head_rice_price_qtl)}/qtl</strong></div>
          <div class="crush-line"><span>Head Rice Revenue (${m.head_rice_yield_kg} kg)</span><strong>${fmtInr(m.head_rice_rev, 1)}</strong></div>
          <div class="crush-line"><span>Tibar + Dubar + Mogra Brokens</span><strong>+${fmtInr(m.brokens_rev, 1)}</strong></div>
          <div class="crush-line"><span>Rice Bran + Husk Credit</span><strong>+${fmtInr(m.byproduct_bran_husk_rev, 1)}</strong></div>
          <div class="crush-line"><span>Landed Combine Paddy Cost</span><strong>-${fmtInr(m.landed_paddy_cost_qtl, 1)}</strong></div>
          <div class="crush-line"><span>Boiling, Sortex, Bags &amp; CC Carry</span><strong>-${fmtInr(m.processing_plus_pack_qtl + m.working_capital_carry_qtl, 1)}</strong></div>
          <div class="crush-line"><span>Breakeven Ex-Mill Rice Floor</span><strong>${fmtInr(m.breakeven_rice_price_qtl)}/qtl</strong></div>
        </div>
      </div>
    `;
  }).join("");
}

/* ---------- 4. Western UP Mandi Landed-Cost Arbitrage ---------- */

function renderMandiArbitrage() {
  document.getElementById("arbVarLabel").textContent = state.variety;
  const rawList = state.snapshot.varieties[state.variety].mandi_arbitrage || [];
  const q = state.mandiSearch.trim().toLowerCase();

  const filtered = rawList.filter((m) => {
    if (state.upOnly && !m.is_western_up) return false;
    if (q && !`${m.mandi_name} ${m.district} ${m.state}`.toLowerCase().includes(q)) return false;
    return true;
  });

  filtered.sort((a, b) => {
    const ka = a[state.mandiSortKey];
    const kb = b[state.mandiSortKey];
    if (typeof ka === "string") {
      return state.mandiSortAsc ? ka.localeCompare(kb) : kb.localeCompare(ka);
    }
    return state.mandiSortAsc ? (ka - kb) : (kb - ka);
  });

  const tbody = document.getElementById("mandiTableBody");
  tbody.innerHTML = filtered.map((m) => {
    const sigCls = m.arb_signal === "STRONG BUY POCKET" ? "buy" : (m.arb_signal === "FAIR PARITY" ? "fair" : "exp");
    const diffCls = m.vs_up_avg_inr <= 0 ? "delta-up" : "delta-down";
    return `
      <tr>
        <td>
          <strong>${esc(m.mandi_name)}</strong>
          <div style="font-size:0.72rem;color:var(--text-muted)">${esc(m.district)}, ${esc(m.state)} ${m.is_western_up ? "· GI UP" : "· Bellwether"}</div>
        </td>
        <td>${esc(m.quote_date)}</td>
        <td><span style="font-size:0.74rem;color:var(--text-secondary)">${esc(m.price_basis)}</span></td>
        <td class="num">${Number(m.arrival_bags).toLocaleString("en-IN")}</td>
        <td class="num"><strong>${fmtInr(m.combine_modal_qtl)}</strong></td>
        <td class="num">${m.distance_km} km <span style="color:var(--text-muted)">(+${fmtInr(m.freight_hamali_qtl)})</span></td>
        <td class="num"><strong>${fmtInr(m.landed_mill_gate_qtl)}</strong></td>
        <td class="num ${diffCls}">${fmtSignedInr(m.vs_up_avg_inr, 0)}</td>
        <td><span class="badge-sig ${sigCls}">${esc(m.arb_signal)}</span></td>
      </tr>
    `;
  }).join("");
}

/* ---------- 5. Godown Stack Tracker & Bank CC Carry ---------- */

function renderGodownInventory() {
  const lots = state.snapshot.inventory_lots || [];
  const tbody = document.getElementById("inventoryTableBody");
  const typeLabels = {
    paddy_combine: "Combine Paddy",
    rice_sella: "Creamy Sella",
    rice_golden_sella: "Golden Sella",
  };

  tbody.innerHTML = lots.map((lt) => {
    const pnlPos = lt.unrealized_total_lakh >= 0;
    const edgePos = lt.net_60d_hold_edge_qtl >= 0;
    const sigCls = lt.signal.includes("HOLD") ? "buy" : (lt.signal.includes("MILL") ? "fair" : "exp");
    return `
      <tr>
        <td><strong>${esc(lt.lot_code)}</strong><div style="font-size:0.7rem;color:var(--text-muted)">${lt.days_held}d held</div></td>
        <td><strong>${esc(lt.variety)}</strong> · ${esc(typeLabels[lt.asset_type] || lt.asset_type)}</td>
        <td>${esc(lt.mandi_origin)}</td>
        <td class="num">${Number(lt.quantity_qtl).toLocaleString("en-IN")}</td>
        <td class="num">${fmtInr(lt.buy_price_qtl)}</td>
        <td class="num" style="color:var(--text-secondary)">+${fmtInr(lt.accrued_carry_qtl, 1)}</td>
        <td class="num"><strong>${fmtInr(lt.spot_market_qtl)}</strong></td>
        <td class="num ${pnlPos ? "delta-up" : "delta-down"}">${lt.unrealized_total_lakh >= 0 ? "+" : ""}₹${lt.unrealized_total_lakh.toFixed(2)}L</td>
        <td class="num ${edgePos ? "delta-up" : "delta-down"}">${fmtSignedInr(lt.net_60d_hold_edge_qtl, 0)}/qtl</td>
        <td><span class="badge-sig ${sigCls}">${esc(lt.signal)}</span></td>
        <td><button type="button" class="btn-del" data-del-lot="${lt.id}" title="Remove stack">✕</button></td>
      </tr>
    `;
  }).join("");

  tbody.querySelectorAll("[data-del-lot]").forEach((btn) => {
    btn.addEventListener("click", async () => {
      const id = btn.dataset.delLot;
      const res = await fetch(`/api/lots/${encodeURIComponent(id)}`, { method: "DELETE" });
      if (res.ok) {
        const data = await res.json();
        state.snapshot.inventory_lots = data.inventory_lots;
        renderGodownInventory();
        showToast("Removed godown stack.");
      }
    });
  });
}

/* ---------- 6. Exporter Deal Tape & Walk-Forward Backtest Audit ---------- */

function renderDealTapeAndBacktest() {
  const deals = state.snapshot.recent_deals || [];
  document.getElementById("dealsCountBadge").textContent = `${deals.length} Live Dispatches`;

  document.getElementById("dealTapeList").innerHTML = deals.map((d) => {
    const gradeLabel = d.grade.replace("_", " ");
    const kettStr = d.kett_whiteness ? ` · KETT ${d.kett_whiteness}+` : "";
    const tonStr = d.tonnage_mt ? ` · ${d.tonnage_mt} MT` : "";
    return `
      <div class="deal-item tabular">
        <div>
          <strong>${esc(d.variety)} ${esc(gradeLabel)}</strong>
          <span style="font-size:0.72rem;color:var(--text-muted)"> · ${esc(d.origin_region)} → ${esc(d.destination)}</span>
          <div class="deal-buyer">Buyer: <strong>${esc(d.buyer_names)}</strong>${esc(kettStr)}${esc(tonStr)} · ${esc(d.quote_date)}</div>
        </div>
        <div class="deal-price">
          ${fmtInr(d.mid_price)}
          <div style="font-size:0.66rem;color:var(--bull);font-weight:700">${d.is_confirmed_deal ? "VYAPAR DONE" : "MARKET QUOTE"}</div>
        </div>
      </div>
    `;
  }).join("");

  // Backtest Audit Scorecard
  document.getElementById("btVarTitle").textContent = state.variety;
  document.getElementById("btAssetCaption").textContent = ASSET_NAMES[state.asset];

  const vd = state.snapshot.varieties[state.variety];
  const btBody = document.getElementById("backtestTableBody");
  btBody.innerHTML = ["paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"].map((ak) => {
    const b14 = vd.forecasts[ak].backtest["14d"];
    return `
      <tr>
        <td><strong>${esc(ASSET_NAMES[ak])}</strong></td>
        <td class="num"><strong>${b14.mape_pct.toFixed(2)}%</strong></td>
        <td class="num">₹${b14.rmse_inr} <span class="delta-up">(vs ₹${b14.naive_rmse_inr})</span></td>
        <td class="num"><strong>${b14.directional_accuracy_pct.toFixed(1)}%</strong></td>
        <td class="num">${b14.conformal_coverage_pct.toFixed(1)}%</td>
      </tr>
    `;
  }).join("");

  drawBacktestCanvas(vd.forecasts[state.asset].backtest_curve_14d || []);

  // Policy & FX Regime Timeline
  const evEl = document.getElementById("eventsTimeline");
  evEl.innerHTML = (state.snapshot.market_events || []).slice(0, 10).map((ev) => `
    <div class="event-row">
      <strong class="tabular">${esc(ev.event_date)}</strong> · <span style="color:var(--gold-bright);font-weight:700">${esc(ev.category)}</span>
      <div style="margin-top:2px">${esc(ev.headline)}</div>
    </div>
  `).join("");
}

function drawBacktestCanvas(btPoints) {
  const canvas = document.getElementById("backtestCanvas");
  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 480;
  const h = 175;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  if (!btPoints.length) return;

  const vals = btPoints.flatMap((p) => [p.actual, p.predicted]);
  const mn = Math.min(...vals) - 60;
  const mx = Math.max(...vals) + 60;
  const pad = { l: 12, r: 52, t: 12, b: 22 };
  const pw = w - pad.l - pad.r;
  const ph = h - pad.t - pad.b;

  const xAt = (i) => pad.l + (i / Math.max(1, btPoints.length - 1)) * pw;
  const yAt = (v) => pad.t + (1 - (v - mn) / Math.max(1, mx - mn)) * ph;

  // Actual Line
  ctx.strokeStyle = "#38bdf8";
  ctx.lineWidth = 2;
  ctx.beginPath();
  btPoints.forEach((p, i) => (i === 0 ? ctx.moveTo(xAt(i), yAt(p.actual)) : ctx.lineTo(xAt(i), yAt(p.actual))));
  ctx.stroke();

  // Predicted Line
  ctx.strokeStyle = "#facc15";
  ctx.lineWidth = 2;
  ctx.setLineDash([4, 3]);
  ctx.beginPath();
  btPoints.forEach((p, i) => (i === 0 ? ctx.moveTo(xAt(i), yAt(p.predicted)) : ctx.lineTo(xAt(i), yAt(p.predicted))));
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = "#94a3b8";
  ctx.font = "600 10px sans-serif";
  ctx.fillText(`₹${Math.round(mx)}`, pad.l + pw + 5, pad.t + 8);
  ctx.fillText(`₹${Math.round(mn)}`, pad.l + pw + 5, pad.t + ph);
  ctx.fillStyle = "#38bdf8";
  ctx.fillText("— Actual", pad.l + 4, h - 5);
  ctx.fillStyle = "#facc15";
  ctx.fillText("--- 14D Predicted", pad.l + 70, h - 5);
}

/* ---------- UI Event Bindings & Modals ---------- */

function setupDialogLightDismiss(dialog) {
  // Fallback backdrop click dismiss for browsers where closedby="any" is not yet active
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog) dialog.close();
  });
}

function initBindings() {
  // Cluster selector
  document.getElementById("clusterSelect").addEventListener("change", (e) => {
    state.cluster = e.target.value;
    loadIntelligence(state.cluster);
    showToast(`Updated freight & mandi landed parity for ${e.target.selectedOptions[0].text}.`);
  });

  // Theme toggle
  document.getElementById("btnThemeToggle").addEventListener("click", () => {
    const root = document.documentElement;
    root.dataset.theme = root.dataset.theme === "light" ? "dark" : "light";
    drawForecastChart();
    const vd = state.snapshot?.varieties?.[state.variety];
    if (vd) drawBacktestCanvas(vd.forecasts[state.asset].backtest_curve_14d || []);
  });

  // Asset tabs
  document.querySelectorAll("[data-asset]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-asset]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.asset = btn.dataset.asset;
      renderForecastCockpit();
      renderDealTapeAndBacktest();
    });
  });

  // Historical range zoom buttons
  document.querySelectorAll("[data-range]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.querySelectorAll("[data-range]").forEach((b) => b.classList.remove("active"));
      btn.classList.add("active");
      state.historyDays = Number(btn.dataset.range);
      drawForecastChart();
    });
  });

  // Crush simulator live inputs
  document.getElementById("crushForm").addEventListener("input", () => {
    clearTimeout(runCrushSimulation._deb);
    runCrushSimulation._deb = setTimeout(runCrushSimulation, 120);
  });
  document.getElementById("btnResetCrush").addEventListener("click", () => {
    syncCrushDefaultsForVariety();
    runCrushSimulation();
  });

  // Mandi filters & sorting
  document.getElementById("chkUpOnly").addEventListener("change", (e) => {
    state.upOnly = e.target.checked;
    renderMandiArbitrage();
  });
  document.getElementById("inpMandiSearch").addEventListener("input", (e) => {
    state.mandiSearch = e.target.value;
    renderMandiArbitrage();
  });
  document.querySelectorAll("#mandiArbTable thead th[data-sort]").forEach((th) => {
    th.addEventListener("click", () => {
      const key = th.dataset.sort;
      if (state.mandiSortKey === key) state.mandiSortAsc = !state.mandiSortAsc;
      else {
        state.mandiSortKey = key;
        state.mandiSortAsc = true;
      }
      renderMandiArbitrage();
    });
  });

  // Sync Live Web & Weather
  document.getElementById("btnSyncLive").addEventListener("click", async () => {
    const btn = document.getElementById("btnSyncLive");
    btn.disabled = true;
    showToast("Syncing Western UP Agro-Weather, USD/INR & SNTC benchmarks...");
    try {
      const res = await fetch("/api/sync-live", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ cluster: state.cluster }),
      });
      if (res.ok) {
        const data = await res.json();
        state.snapshot = data.snapshot;
        renderAll();
        showToast("Live Weather, FX & Market Parity synced.");
      }
    } finally {
      btn.disabled = false;
    }
  });

  // Dialogs
  const ingestDialog = document.getElementById("ingestDialog");
  const addLotDialog = document.getElementById("addLotDialog");
  setupDialogLightDismiss(ingestDialog);
  setupDialogLightDismiss(addLotDialog);

  document.querySelectorAll("[data-close-dialog]").forEach((btn) => {
    btn.addEventListener("click", () => {
      document.getElementById(btn.dataset.closeDialog).close();
    });
  });

  document.getElementById("btnOpenIngest").addEventListener("click", () => {
    document.getElementById("ingestResultBox").hidden = true;
    ingestDialog.showModal();
  });

  document.getElementById("btnLoadSampleSms").addEventListener("click", () => {
    document.getElementById("txtWhatsappInput").value = [
      "28/11/26, 11:45 am - +91 95205 30678: *INTERNATIONAL SMS SERVICE*",
      "DATED-28-11-2026",
      "*KHAIR MANDI-UP {खैर मंडी उत्तरप्रदेश}*",
      "1718 PADDY COMBINED 4580-4760+(45)",
      "1509 PADDY COMBINED 4380-4540+(30)",
      "1121 PADDY COMBINED 4920-5140+(50)",
      "FRESH ARRIVAL 16000 BAGS AROUND",
      "",
      "28/11/26, 2:15 pm - +91 95205 30678: *INTERNATIONAL SMS SERVICE*",
      "DATED-28-11-2026",
      "TODAY",
      "UP LINE SE",
      "NEW 1718 GOLDEN SELA 9680 LOAD",
      "SUPPLE TEK (KS)",
      "KETT 33 PLUS",
      "QUANTITY 150 TON",
      "KE VYAPAR HUYE",
    ].join("\n");
  });

  document.getElementById("inpWhatsappFile").addEventListener("change", async (e) => {
    const file = e.target.files?.[0];
    if (!file) return;
    const text = await file.text();
    document.getElementById("txtWhatsappInput").value = text;
  });

  document.getElementById("ingestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const raw = document.getElementById("txtWhatsappInput").value.trim();
    if (!raw) return;
    const submitBtn = document.getElementById("btnSubmitIngest");
    submitBtn.disabled = true;
    submitBtn.textContent = "Parsing & Retraining...";
    try {
      const res = await fetch("/api/ingest-whatsapp", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ text: raw, cluster: state.cluster }),
      });
      const data = await res.json();
      if (res.ok) {
        state.snapshot = data.snapshot;
        renderAll();
        const box = document.getElementById("ingestResultBox");
        const ing = data.ingestion;
        box.textContent = `Parsed ${ing.paddy_extracted} Mandi Paddy quotes & ${ing.rice_extracted} Rice deals across [${ing.affected_dates.join(", ")}] — all 9 Western UP forecast curves retrained!`;
        box.hidden = false;
        showToast("WhatsApp dispatch ingested & forecasts updated!");
      }
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Parse & Retrain Forecasts";
    }
  });

  // Add Godown Stack
  document.getElementById("btnOpenAddLot").addEventListener("click", () => {
    addLotDialog.showModal();
  });

  document.getElementById("addLotForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const payload = {
      cluster: state.cluster,
      lot_code: document.getElementById("lotCode").value,
      variety: document.getElementById("lotVariety").value,
      asset_type: document.getElementById("lotAssetType").value,
      mandi_origin: document.getElementById("lotOrigin").value,
      quantity_qtl: Number(document.getElementById("lotQty").value),
      buy_price_qtl: Number(document.getElementById("lotBuyPrice").value),
      buy_date: document.getElementById("lotBuyDate").value,
      moisture_pct: Number(document.getElementById("lotMoisture").value),
    };
    const res = await fetch("/api/lots", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
    });
    if (res.ok) {
      const data = await res.json();
      state.snapshot.inventory_lots = data.inventory_lots;
      renderGodownInventory();
      addLotDialog.close();
      showToast(`Saved stack ${payload.lot_code} and updated CC Carry analysis.`);
    }
  });

  window.addEventListener("resize", () => {
    if (!state.snapshot) return;
    drawForecastChart();
    const vd = state.snapshot.varieties[state.variety];
    drawBacktestCanvas(vd.forecasts[state.asset].backtest_curve_14d || []);
  });

  bindChartHover();
}

initBindings();
loadIntelligence().catch((err) => {
  showToast(`Failed to load market intelligence: ${err.message}`);
});
