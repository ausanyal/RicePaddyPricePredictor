/**
 * DhanyaQuant UP — Basmati Paddy, Creamy Sella & Golden Sella Intelligence Client
 * Zero-dependency modern ES module with Retina Canvas charting, Split-Scale Conformal Fan,
 * Live Crush & Reverse Mundra FOB Simulator, Dry-Basis Mandi Arbitrage, and WhatsApp NLP Ingestion.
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

const SOURCE_LABELS = {
  fx: "USD/INR FX",
  weather: "UP Weather",
  mandi_public: "Agmarknet",
  sntc: "SNTC Rice",
  whatsapp_local: "WhatsApp",
};

const state = {
  snapshot: null,
  cluster: "aligarh",
  variety: "1718",
  asset: "paddy_combine_up",
  activeTab: "procurement",
  historyDays: 90,
  upOnly: false,
  mandiSearch: "",
  mandiSortKey: "landed_mill_gate_qtl",
  mandiSortAsc: true,
  arbDryBasis: true,
  arbMoisture: 14.0,
  arbBardana: 0,
  targetFob: null,
  portFreight: 520.0,
  chartGeometry: null,
  intelAbortController: null,
  crushAbortController: null,
  crushSeq: 0,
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

async function readErrorMessage(res) {
  try {
    const errData = await res.json();
    if (errData && typeof errData.error === "string" && errData.error) {
      return errData.error;
    }
  } catch {
    // ignore non-JSON error body
  }
  return `HTTP ${res.status}`;
}

function getActiveArbFobParams(cluster = state.cluster) {
  const effectiveMoisture = state.arbDryBasis ? state.arbMoisture : 14.0;
  const effectiveBardana = state.arbBardana;
  const out = {
    cluster,
    variety: state.variety,
    moisture: effectiveMoisture,
    bardana: effectiveBardana,
  };
  if (state.targetFob !== null && Number.isFinite(state.targetFob) && state.targetFob > 0) {
    out.target_fob = state.targetFob;
  }
  if (Math.abs(state.portFreight - 520.0) > 1e-6 && Number.isFinite(state.portFreight) && state.portFreight >= 0) {
    out.freight_port = state.portFreight;
  }
  return out;
}

function applyExportNetbackByVariety(netbackMap) {
  if (!netbackMap || !state.snapshot?.varieties) return;
  for (const [v, nb] of Object.entries(netbackMap)) {
    const vd = state.snapshot.varieties[v];
    if (vd && nb) {
      vd.export_netback = nb;
      if (vd.crush) vd.crush.export_netback = { ...nb };
    }
  }
}

async function applyUpdatedSnapshot(snap) {
  state.snapshot = snap;
  renderAll({ preserveCrushInputs: true });
  const qp = snap?.query_params || {};
  const active = getActiveArbFobParams();
  const needsResync =
    (qp.cluster && qp.cluster !== active.cluster) ||
    (qp.variety && qp.variety !== active.variety) ||
    qp.moisture === undefined ||
    Math.abs(Number(qp.moisture) - Number(active.moisture)) > 1e-6 ||
    qp.bardana === undefined ||
    Math.abs(Number(qp.bardana) - Number(active.bardana)) > 1e-6 ||
    ((active.target_fob ?? null) !== (qp.target_fob ?? null)) ||
    Math.abs(Number(qp.freight_port ?? 520.0) - Number(active.freight_port ?? 520.0)) > 1e-6;
  if (needsResync) {
    await loadIntelligence(state.cluster, { preserveCrushInputs: true });
  }
}

async function loadIntelligence(cluster = state.cluster, { preserveCrushInputs = false } = {}) {
  if (state.intelAbortController) {
    state.intelAbortController.abort();
  }
  const controller = new AbortController();
  state.intelAbortController = controller;

  const params = new URLSearchParams();
  for (const [k, v] of Object.entries(getActiveArbFobParams(cluster))) {
    params.set(k, String(v));
  }

  try {
    const res = await fetch(`/api/intelligence?${params.toString()}`, {
      signal: controller.signal,
    });
    if (!res.ok) throw new Error(await readErrorMessage(res));
    state.snapshot = await res.json();
    renderAll({ preserveCrushInputs });
  } catch (err) {
    if (err?.name === "AbortError") return;
    throw err;
  }
}

function renderAll({ preserveCrushInputs = false } = {}) {
  if (!state.snapshot) return;
  renderTelemetry();
  renderFreshnessBar();
  renderMorningBrief();
  renderVarietyMatrix();
  renderForecastCockpit();
  if (!preserveCrushInputs) {
    syncCrushDefaultsForVariety();
  }
  runCrushSimulation();
  renderMandiArbitrage();
  renderGodownInventory();
  renderDealTapeAndBacktest();
}

/* ---------- 1. Telemetry, Freshness Bar & Morning Brief ---------- */

function renderTelemetry() {
  const s = state.snapshot;
  const ds = s.dataset_summary || {};
  const lf = s.live_feeds || {};
  const fxVal = lf.usd_inr ?? lf.fx?.usd_inr ?? s.varieties["1718"].export_netback.usd_inr;

  document.getElementById("telFx").textContent = `₹${Number(fxVal).toFixed(2)}`;
  document.getElementById("telRamadan").textContent = `${ds.days_to_ramadan_2027 ?? "—"} Days`;

  const wx = lf.weather_summary || lf.weather;
  if (wx) {
    document.getElementById("telWeather").textContent =
      `${wx.temp_max_c}°C / ${wx.temp_min_c}°C · ${wx.rain_next_7d_mm} mm Rain`;
    document.getElementById("telMoisture").textContent =
      wx.rain_next_7d_mm >= 5 ? "Rain Alert: Watch Moisture" : "Dry Skies · FAQ 14.5–15.8%";
  }

  const totalQuotes = (ds.paddy_quotes_parsed || 0) + (ds.rice_quotes_parsed || 0);
  document.getElementById("telCorpus").textContent = `${totalQuotes.toLocaleString("en-IN")} Quotes`;
  document.getElementById("telMandis").textContent =
    `${ds.up_mandis_tracked || 0} UP Mandis · ${(ds.master_days || 0).toLocaleString("en-IN")} Days`;
}

function renderFreshnessBar() {
  const s = state.snapshot;
  const lf = s.live_feeds || {};
  const sources = lf.sources || {};
  const badgesEl = document.getElementById("freshnessBadges");
  const tsEl = document.getElementById("freshnessTimestamp");
  const anchorDate = s.latest_market_date || s.as_of_market_date || "";
  const syncedAt = lf.synced_at || s.generated_at || anchorDate;

  const keys = Object.keys(SOURCE_LABELS).filter((k) => sources[k]);
  if (keys.length > 0) {
    badgesEl.innerHTML = keys.map((key) => {
      const src = sources[key];
      const status = src.status || "cached_fallback";
      const statusLabel = status === "live"
        ? "Live"
        : (status === "cached_fallback" ? "Cached" : "Fallback");
      const asOf = src.as_of_date || anchorDate;
      const tip = [src.detail || "", src.error ? `Error: ${src.error}` : ""].filter(Boolean).join(" · ");
      return `
        <span class="freshness-badge status-${esc(status)}" data-freshness="${esc(key)}" data-source="${esc(key)}" data-source-status="${esc(status)}" title="${esc(tip)}">
          <span class="freshness-dot" aria-hidden="true"></span>
          ${esc(SOURCE_LABELS[key])}: <strong>${esc(statusLabel)}</strong> · <span class="tabular">${esc(asOf)}</span>
        </span>
      `;
    }).join("");
  } else {
    badgesEl.innerHTML = `
      <span class="freshness-badge status-cached_fallback" data-freshness="fx" data-source-status="cached_fallback">
        <span class="freshness-dot" aria-hidden="true"></span>
        FX &amp; Weather: <strong>Cached</strong> · <span class="tabular">${esc(anchorDate)}</span>
      </span>
      <span class="freshness-badge status-cached_fallback" data-freshness="mandi_public" data-source-status="cached_fallback">
        <span class="freshness-dot" aria-hidden="true"></span>
        Mandi Corpus: <strong>Cached</strong> · <span class="tabular">${esc(anchorDate)}</span>
      </span>
    `;
  }

  const modeTag = lf.refresh_mode ? ` (${lf.refresh_mode})` : "";
  tsEl.innerHTML = `Synced: <strong>${esc(syncedAt)}</strong>${esc(modeTag)} · Anchor: <strong id="asOfDate">${esc(anchorDate)}</strong>`;
}

function updateReverseFobBadges(exportNetback, { updateTopPill = true } = {}) {
  if (!exportNetback) return;
  const maxBid = Number(exportNetback.max_safe_paddy_bid_inr || 0);
  const headroom = Number(exportNetback.headroom_inr || 0);
  const targetFob = exportNetback.target_fob_usd_mt ?? exportNetback.golden_fob_usd_mt;
  const headroomCls = headroom >= 0 ? "delta-up" : "delta-down";

  if (updateTopPill) {
    const topPill = document.getElementById("maxSafePaddyBid");
    if (topPill) {
      topPill.innerHTML = `Max Safe Paddy Bid (Mundra FOB $${esc(targetFob)}/MT): <strong>${fmtInr(maxBid)}/qtl</strong> <span class="${headroomCls}">(${fmtSignedInr(headroom)} headroom)</span>`;
    }
  }

  const crushPill = document.getElementById("mundraNetbackBadge");
  if (crushPill) {
    const sFob = exportNetback.sella_fob_usd_mt ?? exportNetback.implied_fob_mundra_sella_usd_mt;
    const gFob = exportNetback.golden_fob_usd_mt ?? exportNetback.implied_fob_mundra_golden_usd_mt;
    crushPill.innerHTML = `Max Safe Paddy Bid: <strong>${fmtInr(maxBid)}/qtl</strong> · Mundra Parity: Sella $${esc(sFob)} / Golden $${esc(gFob)} MT (@ ₹${esc(exportNetback.usd_inr)}/USD)`;
  }
}

function renderMorningBrief() {
  const s = state.snapshot;
  const vd = s.varieties[state.variety];
  const brief = s.morning_brief_by_variety?.[state.variety] || s.morning_brief || {};
  const lines = Array.isArray(brief.summary_lines) && brief.summary_lines.length >= 3
    ? brief.summary_lines.slice(0, 3)
    : [
        `Procurement: Monitor ${state.variety} Western UP mandi landed parity before bidding.`,
        `Milling: Compare Creamy Sella vs. Golden Sella forward crush margins.`,
        `Working Capital: Weigh 60D forecast appreciation against 10.5% CC carry.`,
      ];

  const listEl = document.getElementById("morningBriefList");
  listEl.innerHTML = lines.map((line, idx) => {
    const colonIdx = String(line).indexOf(":");
    if (colonIdx > 0 && colonIdx < 24) {
      const label = line.slice(0, colonIdx);
      const body = line.slice(colonIdx + 1).trim();
      return `<li class="brief-line" data-brief-line="${idx}"><strong>${esc(label)}:</strong> ${esc(body)}</li>`;
    }
    return `<li class="brief-line" data-brief-line="${idx}">${esc(line)}</li>`;
  }).join("");

  updateReverseFobBadges(vd.export_netback || vd.crush?.export_netback, { updateTopPill: true });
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
      const hadCustomFob = state.targetFob !== null || Math.abs(state.portFreight - 520.0) > 1e-6;
      state.variety = btn.dataset.selectVariety;
      if (hadCustomFob) {
        state.targetFob = null;
        state.portFreight = 520.0;
        renderAll();
        loadIntelligence(state.cluster).catch((err) => showToast(`Variety load failed: ${err.message}`));
      } else {
        renderAll();
      }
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

  // Verdict Banner & Honest Confidence Chip
  document.getElementById("verdictBadge").textContent = f.recommendation.verdict;
  document.getElementById("verdictRationale").textContent = f.recommendation.rationale;

  const b14 = f.backtest?.["14d"] || f.backtest || {};
  const skill = Number(b14.skill_vs_naive_pct ?? 0);
  const cov = Number(b14.empirical_coverage_pct ?? b14.conformal_coverage_pct ?? 0);
  const nReal = Number(b14.n_eval_real ?? 0);
  const tier = b14.confidence_tier || "Low";
  const skillCls = skill > 0 ? "delta-up" : (skill < 0 ? "delta-down" : "delta-neutral");
  const confBadge = document.getElementById("forecastConfidenceBadge");
  if (confBadge) {
    confBadge.innerHTML = `Confidence: <strong>${esc(tier)}</strong> · 14D Skill: <strong class="${skillCls}">${fmtSignedPct(skill)}</strong> · Cov: <strong>${cov.toFixed(1)}%</strong> (n=${nReal})`;
  }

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

function drawRoundedPill(ctx, x, y, w, h, r) {
  ctx.beginPath();
  ctx.roundRect(x, y, w, h, r);
}

function placeMarkerBadge(ctx, anchorX, text, textColor, bgColor, borderColor, placed, plotLeft, plotRight, padTop) {
  ctx.save();
  ctx.font = "700 10px -apple-system, BlinkMacSystemFont, sans-serif";
  const tw = ctx.measureText(text).width;
  const bw = tw + 12;
  const bh = 15;
  const bx = Math.max(plotLeft + 2, Math.min(plotRight - bw - 2, anchorX - bw / 2));

  let lane = 0;
  const collidesLane0 = placed.some((p) => p.lane === 0 && !(bx + bw + 6 <= p.x || bx >= p.x + p.w + 6));
  if (collidesLane0) lane = 1;

  const by = lane === 0 ? 4 : 21;
  placed.push({ x: bx, y: by, w: bw, h: bh, lane });

  // Leader tick from badge bottom to plotTop
  ctx.strokeStyle = borderColor;
  ctx.lineWidth = 1;
  ctx.beginPath();
  ctx.moveTo(anchorX, by + bh);
  ctx.lineTo(anchorX, padTop);
  ctx.stroke();

  ctx.fillStyle = bgColor;
  ctx.strokeStyle = borderColor;
  drawRoundedPill(ctx, bx, by, bw, bh, 4);
  ctx.fill();
  ctx.stroke();

  ctx.fillStyle = textColor;
  ctx.textAlign = "center";
  ctx.textBaseline = "middle";
  ctx.fillText(text, bx + bw / 2, by + bh / 2 + 0.5);
  ctx.restore();
}

function drawForecastChart() {
  const canvas = document.getElementById("priceForecastCanvas");
  if (!canvas || canvas.offsetParent === null || canvas.clientWidth === 0) return;

  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const cssW = canvas.clientWidth;
  const cssH = Math.round(Math.min(410, Math.max(270, cssW * 0.42)));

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
  if (!histSlice.length) return;

  const pad = { top: 38, right: cssW < 460 ? 54 : 64, bottom: 52, left: 14 };
  const plotW = Math.max(80, cssW - pad.left - pad.right);
  const plotH = Math.max(100, cssH - pad.top - pad.bottom - 36);
  const volTop = pad.top + plotH + 8;
  const volH = 26;

  const pivotIdx = Math.max(0, histSlice.length - 1);
  const totalN = histSlice.length + fCurve.length;
  const splitScale = state.historyDays > 180 && fCurve.length > 0;
  const histShare = splitScale ? 0.72 : (pivotIdx / Math.max(1, totalN - 1));
  const todayX = pad.left + plotW * histShare;

  const xAt = (idx) => {
    if (idx <= pivotIdx) {
      return pad.left + (idx / Math.max(1, pivotIdx)) * (plotW * histShare);
    }
    return todayX + ((idx - pivotIdx) / Math.max(1, fCurve.length)) * (plotW * (1 - histShare));
  };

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

  // Subtle shaded forecast zone background
  ctx.fillStyle = isLight ? "rgba(217,119,6,0.035)" : "rgba(250,204,21,0.03)";
  ctx.fillRect(todayX, pad.top, pad.left + plotW - todayX, plotH);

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
  const histPlotW = plotW * histShare;
  const barW = Math.max(1, histPlotW / Math.max(1, histSlice.length) - 0.6);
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
  const spotVal = Number(histSlice[pivotIdx][state.asset]);
  if (fCurve.length > 0) {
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
  }

  // Vertical "TODAY" Divider
  ctx.save();
  ctx.strokeStyle = isLight ? "rgba(180,83,9,0.55)" : "rgba(250,204,21,0.55)";
  ctx.setLineDash([3, 3]);
  ctx.beginPath();
  ctx.moveTo(todayX, pad.top);
  ctx.lineTo(todayX, volTop + volH);
  ctx.stroke();
  ctx.restore();

  // 2-Lane Collision-Free Header Badges (TODAY + PRE-RAMADAN PEAK)
  const placedBadges = [];
  placeMarkerBadge(
    ctx,
    todayX,
    "TODAY",
    predCol,
    isLight ? "rgba(254,243,199,0.92)" : "rgba(30,27,18,0.92)",
    isLight ? "rgba(217,119,6,0.55)" : "rgba(250,204,21,0.55)",
    placedBadges,
    pad.left,
    pad.left + plotW,
    pad.top
  );

  // Ramadan Pre-Buying Window Marker (~Day 45 ahead)
  if (fCurve.length >= 45) {
    const ramX = xAt(pivotIdx + 45);
    ctx.save();
    ctx.strokeStyle = "rgba(16,185,129,0.45)";
    ctx.setLineDash([2, 4]);
    ctx.beginPath();
    ctx.moveTo(ramX, pad.top);
    ctx.lineTo(ramX, pad.top + plotH);
    ctx.stroke();
    ctx.restore();

    const ramLabel = cssW < 460 ? "RAMADAN PEAK" : "PRE-RAMADAN PEAK";
    placeMarkerBadge(
      ctx,
      ramX,
      ramLabel,
      isLight ? "#059669" : "#10b981",
      isLight ? "rgba(209,250,229,0.92)" : "rgba(6,40,30,0.92)",
      "rgba(16,185,129,0.55)",
      placedBadges,
      pad.left,
      pad.left + plotW,
      pad.top
    );
  }

  // Split-scale X-axis hint in forecast arrival track (strictly bounded inside foreW)
  if (splitScale) {
    ctx.save();
    ctx.fillStyle = txtCol;
    ctx.font = "600 9.5px -apple-system, BlinkMacSystemFont, sans-serif";
    ctx.textAlign = "right";
    const foreW = pad.left + plotW - todayX;
    const hintCandidates = cssW < 460
      ? ["90D Forecast (28%)", "90D (28%)"]
      : ["Split Scale · 90D Forecast Expanded (28%)", "90D Forecast (28%)", "90D (28%)"];
    const chosenHint = hintCandidates.find((cand) => ctx.measureText(cand).width <= foreW - 8);
    if (chosenHint) {
      ctx.fillText(chosenHint, pad.left + plotW - 4, volTop + volH - 4);
    }
    ctx.restore();
  }

  // X-Axis Date Ticks (compact formatting on narrow/split-scale + priority-based collision culling)
  ctx.fillStyle = txtCol;
  ctx.font = "500 10.5px -apple-system, BlinkMacSystemFont, sans-serif";
  const useCompactDates = plotW < 540 || splitScale;
  const formatTickLabel = (idx) => {
    const iso = idx <= pivotIdx
      ? histSlice[idx].date
      : fCurve[idx - pivotIdx - 1].date;
    if (!useCompactDates) return iso;
    if (state.historyDays > 365 && idx < pivotIdx) {
      return iso.slice(2, 7);
    }
    return iso.slice(5);
  };

  const endIdx = totalN - 1;
  const priorityCandidates = [0, endIdx];
  if (pivotIdx > 0 && pivotIdx < endIdx) {
    priorityCandidates.push(pivotIdx);
  }
  if (splitScale) {
    if (fCurve.length >= 45) priorityCandidates.push(pivotIdx + 45);
    priorityCandidates.push(Math.round(pivotIdx * 0.35), Math.round(pivotIdx * 0.7));
  } else if (plotW >= 540) {
    for (let t = 1; t < 6; t++) {
      priorityCandidates.push(Math.round((t / 6) * endIdx));
    }
  } else {
    priorityCandidates.push(Math.round(endIdx * 0.25), Math.round(endIdx * 0.75));
  }

  const plotLeft = pad.left;
  const plotRight = pad.left + plotW;
  const placedTicks = [];
  const seenIdx = new Set();

  for (const idx of priorityCandidates) {
    if (idx < 0 || idx >= totalN || seenIdx.has(idx)) continue;
    seenIdx.add(idx);

    const label = formatTickLabel(idx);
    const tw = ctx.measureText(label).width;
    const drawX = idx === 0 ? plotLeft : (idx === endIdx ? plotRight : xAt(idx));
    const align = idx === 0 ? "left" : (idx === endIdx ? "right" : "center");
    const left = align === "left" ? drawX : (align === "right" ? drawX - tw : drawX - tw / 2);
    const right = left + tw;

    if (left < plotLeft || right > plotRight) continue;
    const collides = placedTicks.some((p) => !(p.right + 10 <= left || right + 10 <= p.left));
    if (collides) continue;

    placedTicks.push({ idx, x: drawX, align, label, left, right });
  }

  placedTicks.sort((a, b) => a.idx - b.idx);
  placedTicks.forEach((t) => {
    ctx.textAlign = t.align;
    ctx.fillText(t.label, t.x, cssH - 8);
  });

  state.chartGeometry = {
    cssW, cssH, pad, plotW, totalN, pivotIdx, todayX, histShare, histSlice, fCurve, xAt, yAt,
  };
}

/* Interactive Chart Pointer Tooltip (supports split-scale X inversion) */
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

    let idx;
    if (mx <= g.todayX || g.fCurve.length === 0) {
      const span = Math.max(1, g.todayX - g.pad.left);
      idx = Math.round(((mx - g.pad.left) / span) * g.pivotIdx);
      idx = Math.max(0, Math.min(g.pivotIdx, idx));
    } else {
      const fSpan = Math.max(1, g.pad.left + g.plotW - g.todayX);
      const step = Math.round(((mx - g.todayX) / fSpan) * g.fCurve.length);
      idx = g.pivotIdx + Math.max(1, Math.min(g.fCurve.length, step));
    }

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
    const leftPos = Math.min(Math.max(8, rect.width - 205), Math.max(10, mx + 14));
    tip.style.left = `${leftPos}px`;
    tip.style.top = "18px";
  });

  canvas.addEventListener("pointerleave", () => {
    tip.hidden = true;
  });
}

/* ---------- 3. Forward Crush & Sella vs Golden Sella Optimizer ---------- */

function getHorizonRicePrices(vd, horizonMode) {
  if (horizonMode === "30d") {
    return {
      sella: Math.round(vd.forecasts.rice_sella_up.horizons["30d"].p50_base),
      golden: Math.round(vd.forecasts.rice_golden_sella_up.horizons["30d"].p50_base),
      holdMonths: 1.0,
    };
  }
  if (horizonMode === "60d") {
    return {
      sella: Math.round(vd.forecasts.rice_sella_up.horizons["60d"].p50_base),
      golden: Math.round(vd.forecasts.rice_golden_sella_up.horizons["60d"].p50_base),
      holdMonths: 2.0,
    };
  }
  return {
    sella: Math.round(vd.forecasts.rice_sella_up.spot_price),
    golden: Math.round(vd.forecasts.rice_golden_sella_up.spot_price),
    holdMonths: 0.25,
  };
}

function syncCrushPricesFromHorizon() {
  const vd = state.snapshot.varieties[state.variety];
  const horizonMode = document.getElementById("inpCrushHorizon").value;
  const hp = getHorizonRicePrices(vd, horizonMode);
  document.getElementById("inpSellaPrice").value = hp.sella;
  document.getElementById("inpGoldenPrice").value = hp.golden;
}

function syncCrushDefaultsForVariety() {
  const vd = state.snapshot.varieties[state.variety];
  const defs = vd.crush.default_params;
  document.getElementById("crushVarLabel").textContent = state.variety;
  document.getElementById("resetVarTag").textContent = state.variety;
  document.getElementById("inpPaddyPrice").value = Math.round(vd.forecasts.paddy_combine_up.spot_price);
  document.getElementById("inpMoisture").value = defs.moisture_arrival_pct;
  document.getElementById("inpSellaHead").value = defs.sella.head_rice_pct;
  document.getElementById("inpGoldenHead").value = defs.golden_sella.head_rice_pct;

  syncCrushPricesFromHorizon();

  const branEl = document.getElementById("inpBranRate");
  const huskEl = document.getElementById("inpHuskRate");
  const brokenEl = document.getElementById("inpBrokenRate");
  const rejEl = document.getElementById("inpRejectionPct");
  const fobEl = document.getElementById("inpTargetFob");
  const portEl = document.getElementById("inpPortFreight");

  if (branEl) branEl.value = "22.5";
  if (huskEl) huskEl.value = "5.2";
  if (brokenEl) brokenEl.value = "";
  if (rejEl) rejEl.value = "0";
  const nb = vd.export_netback || vd.crush?.export_netback;
  if (fobEl && nb) fobEl.value = Math.round(nb.target_fob_usd_mt || nb.golden_fob_usd_mt || 0);
  if (portEl) portEl.value = "520";
  state.targetFob = null;
  state.portFreight = 520.0;

  updateReverseFobBadges(nb, { updateTopPill: false });
}

async function runCrushSimulation() {
  if (state.crushAbortController) {
    state.crushAbortController.abort();
  }
  const controller = new AbortController();
  state.crushAbortController = controller;
  const reqSeq = ++state.crushSeq;

  const vd = state.snapshot.varieties[state.variety];
  const horizonMode = document.getElementById("inpCrushHorizon").value;
  const hp = getHorizonRicePrices(vd, horizonMode);

  const paddyPrice = Number(document.getElementById("inpPaddyPrice").value || vd.forecasts.paddy_combine_up.spot_price);
  const sellaPrice = Number(document.getElementById("inpSellaPrice").value || hp.sella);
  const goldenPrice = Number(document.getElementById("inpGoldenPrice").value || hp.golden);

  const branVal = document.getElementById("inpBranRate")?.value;
  const huskVal = document.getElementById("inpHuskRate")?.value;
  const brokenVal = document.getElementById("inpBrokenRate")?.value;
  const rejVal = document.getElementById("inpRejectionPct")?.value;
  const fobVal = document.getElementById("inpTargetFob")?.value;
  const portVal = document.getElementById("inpPortFreight")?.value;

  const overrides = {
    moisture_pct: Number(document.getElementById("inpMoisture").value || 15.8),
    mandi_tax_pct: Number(document.getElementById("inpMandiTax").value || 2.0),
    arthiya_pct: Number(document.getElementById("inpArthiya").value || 1.5),
    cc_interest_pa: Number(document.getElementById("inpCcRate").value || 10.5),
    sella_head_pct: Number(document.getElementById("inpSellaHead").value || 45.5),
    golden_sella_head_pct: Number(document.getElementById("inpGoldenHead").value || 46.8),
    hold_months: hp.holdMonths,
  };

  if (branVal !== undefined && branVal !== "") overrides.bran_rate_kg = Number(branVal);
  if (huskVal !== undefined && huskVal !== "") overrides.husk_rate_kg = Number(huskVal);
  if (brokenVal !== undefined && brokenVal.trim() !== "") overrides.broken_rate = Number(brokenVal);
  if (rejVal !== undefined && rejVal !== "") overrides.rejection_pct = Number(rejVal);

  const payload = {
    variety: state.variety,
    paddy_price: paddyPrice,
    sella_price: sellaPrice,
    golden_price: goldenPrice,
    overrides,
  };
  if (fobVal !== undefined && fobVal.trim() !== "" && Number(fobVal) > 0) {
    payload.target_fob_usd_mt = Number(fobVal);
  }
  if (portVal !== undefined && portVal.trim() !== "" && Number(portVal) >= 0) {
    payload.port_freight_inr = Number(portVal);
  }

  try {
    const res = await fetch("/api/crush-simulate", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(payload),
      signal: controller.signal,
    });
    if (!res.ok) {
      throw new Error(await readErrorMessage(res));
    }
    const cr = await res.json();
    if (reqSeq !== state.crushSeq) return;
    renderCrushCards(cr, horizonMode);
    if (cr.export_netback) {
      updateReverseFobBadges(cr.export_netback, { updateTopPill: false });
    }
  } catch (err) {
    if (err?.name === "AbortError") return;
    showToast(`Crush simulation failed: ${err.message}`);
  }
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
    const katoti = Number(m.moisture_katoti_inr || 0);
    const bardana = Number(m.bardana_inr || 0);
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
        <td class="num" style="color:var(--text-secondary)">+${fmtInr(katoti)} / +${fmtInr(bardana)}</td>
        <td class="num" data-landed-inr="${esc(m.landed_mill_gate_qtl)}"><strong>${fmtInr(m.landed_mill_gate_qtl)}</strong></td>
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
      btn.disabled = true;
      try {
        const params = new URLSearchParams();
        for (const [k, v] of Object.entries(getActiveArbFobParams())) {
          params.set(k, String(v));
        }
        params.set("active_variety", state.variety);
        const res = await fetch(
          `/api/lots/${encodeURIComponent(id)}?${params.toString()}`,
          { method: "DELETE" }
        );
        if (!res.ok) {
          throw new Error(await readErrorMessage(res));
        }
        const data = await res.json();
        state.snapshot.inventory_lots = data.inventory_lots;
        if (data.morning_brief) state.snapshot.morning_brief = data.morning_brief;
        if (data.morning_brief_by_variety) state.snapshot.morning_brief_by_variety = data.morning_brief_by_variety;
        if (data.export_netback_by_variety) applyExportNetbackByVariety(data.export_netback_by_variety);
        renderGodownInventory();
        renderMorningBrief();
        showToast("Removed godown stack.");
      } catch (err) {
        if (err?.name === "AbortError") return;
        btn.disabled = false;
        showToast(`Failed to remove godown stack: ${err.message}`);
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

  // Backtest Audit Scorecard (Honest Skill & Confidence Rendering)
  document.getElementById("btVarTitle").textContent = state.variety;
  document.getElementById("btAssetCaption").textContent = ASSET_NAMES[state.asset];

  const vd = state.snapshot.varieties[state.variety];
  const btBody = document.getElementById("backtestTableBody");
  btBody.innerHTML = ["paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"].map((ak) => {
    const b14 = vd.forecasts[ak].backtest["14d"] || vd.forecasts[ak].backtest;
    const modelRmse = b14.model_rmse_inr ?? b14.rmse_inr;
    const naiveRmse = b14.naive_rmse_inr;
    const skill = Number(b14.skill_vs_naive_pct ?? 0);
    const skillCls = skill > 0 ? "delta-up" : (skill < 0 ? "delta-down" : "delta-neutral");
    const cov = Number(b14.empirical_coverage_pct ?? b14.conformal_coverage_pct ?? 0);
    const nReal = Number(b14.n_eval_real ?? 0);
    const tier = b14.confidence_tier || "Low";
    const tierCls = tier === "High" ? "buy" : (tier === "Moderate" ? "fair" : "exp");

    return `
      <tr>
        <td><strong>${esc(ASSET_NAMES[ak])}</strong></td>
        <td class="num"><strong>${Number(b14.mape_pct || 0).toFixed(2)}%</strong></td>
        <td class="num">₹${esc(modelRmse)} <span class="${skillCls}">(${fmtSignedPct(skill)} vs ₹${esc(naiveRmse)})</span></td>
        <td class="num"><strong>${Number(b14.directional_accuracy_pct || 0).toFixed(1)}%</strong></td>
        <td class="num">${cov.toFixed(1)}% <span style="color:var(--text-muted)">(n=${nReal})</span> <span class="badge-sig ${tierCls}">${esc(tier)}</span></td>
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
  if (!canvas || canvas.offsetParent === null || canvas.clientWidth === 0) return;

  const ctx = canvas.getContext("2d");
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth;
  const h = 175;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  if (!btPoints.length) return;

  const isLight = document.documentElement.dataset.theme === "light";
  const actualCol = isLight ? "#0284c7" : "#38bdf8";
  const predCol = isLight ? "#d97706" : "#facc15";
  const txtCol = isLight ? "#475569" : "#94a3b8";

  const vals = btPoints.flatMap((p) => [p.actual, p.predicted]);
  const mn = Math.min(...vals) - 60;
  const mx = Math.max(...vals) + 60;
  const pad = { l: 12, r: 54, t: 12, b: 22 };
  const pw = Math.max(60, w - pad.l - pad.r);
  const ph = h - pad.t - pad.b;

  const xAt = (i) => pad.l + (i / Math.max(1, btPoints.length - 1)) * pw;
  const yAt = (v) => pad.t + (1 - (v - mn) / Math.max(1, mx - mn)) * ph;

  // Actual Line
  ctx.strokeStyle = actualCol;
  ctx.lineWidth = 2;
  ctx.beginPath();
  btPoints.forEach((p, i) => (i === 0 ? ctx.moveTo(xAt(i), yAt(p.actual)) : ctx.lineTo(xAt(i), yAt(p.actual))));
  ctx.stroke();

  // Predicted Line
  ctx.strokeStyle = predCol;
  ctx.lineWidth = 2;
  ctx.setLineDash([4, 3]);
  ctx.beginPath();
  btPoints.forEach((p, i) => (i === 0 ? ctx.moveTo(xAt(i), yAt(p.predicted)) : ctx.lineTo(xAt(i), yAt(p.predicted))));
  ctx.stroke();
  ctx.setLineDash([]);

  ctx.fillStyle = txtCol;
  ctx.font = "600 10px sans-serif";
  ctx.fillText(`₹${Math.round(mx)}`, pad.l + pw + 5, pad.t + 8);
  ctx.fillText(`₹${Math.round(mn)}`, pad.l + pw + 5, pad.t + ph);
  ctx.fillStyle = actualCol;
  ctx.fillText("— Actual", pad.l + 4, h - 5);
  ctx.fillStyle = predCol;
  ctx.fillText("--- 14D Predicted", pad.l + 70, h - 5);
}

/* ---------- 7. Primary Segmented Navigation ---------- */

function setActiveTab(view) {
  state.activeTab = view;
  const tabs = [...document.querySelectorAll('#primaryNav [role="tab"][data-view]')];
  tabs.forEach((tab) => {
    const isSel = tab.dataset.view === view;
    tab.classList.toggle("active", isSel);
    tab.setAttribute("aria-selected", isSel ? "true" : "false");
    tab.setAttribute("tabindex", isSel ? "0" : "-1");
  });

  document.querySelectorAll("[data-view-panel]").forEach((panel) => {
    panel.hidden = panel.dataset.viewPanel !== view;
  });

  requestAnimationFrame(() => {
    if (!state.snapshot) return;
    if (view === "procurement") {
      drawForecastChart();
    } else if (view === "audit") {
      const vd = state.snapshot.varieties[state.variety];
      drawBacktestCanvas(vd.forecasts[state.asset].backtest_curve_14d || []);
    }
  });
}

/* ---------- UI Event Bindings & Modals ---------- */

function setupDialogLightDismiss(dialog) {
  dialog.addEventListener("click", (e) => {
    if (e.target === dialog) dialog.close();
  });
}

function initBindings() {
  // Primary 4-tab navigation + ArrowLeft/ArrowRight keyboard support
  const tabs = [...document.querySelectorAll('#primaryNav [role="tab"][data-view]')];
  tabs.forEach((tab, idx) => {
    tab.addEventListener("click", () => setActiveTab(tab.dataset.view));
    tab.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const nextIdx = e.key === "ArrowRight"
        ? (idx + 1) % tabs.length
        : (idx - 1 + tabs.length) % tabs.length;
      tabs[nextIdx].focus();
      setActiveTab(tabs[nextIdx].dataset.view);
    });
  });

  // Cluster selector
  document.getElementById("clusterSelect").addEventListener("change", (e) => {
    state.cluster = e.target.value;
    loadIntelligence(state.cluster).catch((err) => showToast(`Cluster load failed: ${err.message}`));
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

  // Asset tabs (keep distinct from #primaryNav.primary-tabs)
  const assetButtons = [...document.querySelectorAll("[data-asset]")];
  assetButtons.forEach((btn, idx) => {
    const activateAsset = () => {
      assetButtons.forEach((b) => {
        const isSel = b === btn;
        b.classList.toggle("active", isSel);
        b.setAttribute("aria-selected", isSel ? "true" : "false");
      });
      state.asset = btn.dataset.asset;
      renderForecastCockpit();
      renderDealTapeAndBacktest();
    };
    btn.addEventListener("click", activateAsset);
    btn.addEventListener("keydown", (e) => {
      if (e.key !== "ArrowRight" && e.key !== "ArrowLeft") return;
      e.preventDefault();
      const nextIdx = e.key === "ArrowRight"
        ? (idx + 1) % assetButtons.length
        : (idx - 1 + assetButtons.length) % assetButtons.length;
      assetButtons[nextIdx].focus();
      assetButtons[nextIdx].click();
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
  document.getElementById("inpCrushHorizon").addEventListener("change", () => {
    if (state.snapshot) syncCrushPricesFromHorizon();
  });

  const targetFobInput = document.getElementById("inpTargetFob");
  if (targetFobInput) {
    const syncTargetFobState = () => {
      const raw = targetFobInput.value.trim();
      state.targetFob = raw !== "" && Number(raw) > 0 ? Number(raw) : null;
    };
    targetFobInput.addEventListener("input", syncTargetFobState);
    targetFobInput.addEventListener("change", syncTargetFobState);
  }
  const portFreightInput = document.getElementById("inpPortFreight");
  if (portFreightInput) {
    const syncPortFreightState = () => {
      const raw = portFreightInput.value.trim();
      state.portFreight = raw !== "" && Number(raw) >= 0 ? Number(raw) : 520.0;
    };
    portFreightInput.addEventListener("input", syncPortFreightState);
    portFreightInput.addEventListener("change", syncPortFreightState);
  }

  document.getElementById("crushForm").addEventListener("input", () => {
    clearTimeout(runCrushSimulation._deb);
    runCrushSimulation._deb = setTimeout(runCrushSimulation, 80);
  });
  document.getElementById("crushForm").addEventListener("change", () => {
    clearTimeout(runCrushSimulation._deb);
    runCrushSimulation._deb = setTimeout(runCrushSimulation, 80);
  });

  document.getElementById("btnResetCrush").addEventListener("click", () => {
    syncCrushDefaultsForVariety();
    runCrushSimulation();
  });

  // Mandi Dry-Basis Moisture Katoti & Bardana controls (debounced server recalculation)
  const triggerArbRefresh = () => {
    const dryEl = document.getElementById("chkDryBasis");
    const moistEl = document.getElementById("inpArbMoisture");
    const bardEl = document.getElementById("inpArbBardana");
    state.arbDryBasis = dryEl ? dryEl.checked : true;
    const mVal = Number(moistEl?.value);
    const bVal = Number(bardEl?.value);
    state.arbMoisture = Number.isFinite(mVal) ? Math.min(45, Math.max(0, mVal)) : 14.0;
    state.arbBardana = Number.isFinite(bVal) ? Math.min(500, Math.max(0, bVal)) : 0;
    if (moistEl) moistEl.disabled = !state.arbDryBasis;

    clearTimeout(triggerArbRefresh._deb);
    triggerArbRefresh._deb = setTimeout(() => {
      loadIntelligence(state.cluster, { preserveCrushInputs: true }).catch((err) => {
        showToast(`Failed to recalculate mandi parity: ${err.message}`);
      });
    }, 40);
  };

  document.getElementById("chkDryBasis").addEventListener("change", triggerArbRefresh);
  document.getElementById("inpArbMoisture").addEventListener("input", triggerArbRefresh);
  document.getElementById("inpArbMoisture").addEventListener("change", triggerArbRefresh);
  document.getElementById("inpArbBardana").addEventListener("input", triggerArbRefresh);
  document.getElementById("inpArbBardana").addEventListener("change", triggerArbRefresh);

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
        body: JSON.stringify({ ...getActiveArbFobParams(), active_variety: state.variety }),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      const data = await res.json();
      await applyUpdatedSnapshot(data.snapshot);
      showToast("Live Weather, FX & Market Parity synced.");
    } catch (err) {
      if (err?.name === "AbortError") return;
      showToast(`Live sync failed: ${err.message}`);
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

  // Multi-screenshot queue (file picker, drag-and-drop, and Cmd+V / Ctrl+V clipboard paste)
  let queuedScreenshotFiles = [];
  const dropzone = document.getElementById("screenshotDropzone");
  const imgInput = document.getElementById("inpWhatsappImages");
  const queueStatus = document.getElementById("screenshotQueueStatus");

  const updateScreenshotQueueUi = () => {
    if (!dropzone || !queueStatus) return;
    if (queuedScreenshotFiles.length > 0) {
      dropzone.classList.add("has-files");
      const names = queuedScreenshotFiles.map((f) => f.name || "screenshot.png").slice(0, 3).join(", ");
      const more = queuedScreenshotFiles.length > 3 ? ` +${queuedScreenshotFiles.length - 3} more` : "";
      queueStatus.textContent = `${queuedScreenshotFiles.length} screenshot(s) ready for OCR (${names}${more}) — click "Parse, Save & Retrain Forecasts"`;
    } else {
      dropzone.classList.remove("has-files");
      queueStatus.textContent = "Select up to 10 screenshots at once; OCR extracts all mandis & rates automatically";
    }
  };

  const stageImageFiles = (fileList) => {
    const imgs = [...(fileList || [])].filter((f) => f && f.type && f.type.startsWith("image/"));
    if (!imgs.length) return;
    queuedScreenshotFiles = [...queuedScreenshotFiles, ...imgs].slice(0, 10);
    updateScreenshotQueueUi();
  };

  if (imgInput) {
    imgInput.addEventListener("change", (e) => stageImageFiles(e.target.files));
  }
  if (dropzone) {
    ["dragenter", "dragover"].forEach((evName) => {
      dropzone.addEventListener(evName, (e) => {
        e.preventDefault();
        dropzone.classList.add("drag-active");
      });
    });
    ["dragleave", "drop"].forEach((evName) => {
      dropzone.addEventListener(evName, (e) => {
        e.preventDefault();
        dropzone.classList.remove("drag-active");
      });
    });
    dropzone.addEventListener("drop", (e) => stageImageFiles(e.dataTransfer?.files));
  }

  ingestDialog.addEventListener("paste", (e) => {
    const items = [...(e.clipboardData?.items || [])];
    const imgFiles = items
      .filter((it) => it.kind === "file" && it.type.startsWith("image/"))
      .map((it) => it.getAsFile())
      .filter(Boolean);
    if (imgFiles.length > 0) {
      e.preventDefault();
      stageImageFiles(imgFiles);
      showToast(`Staged ${imgFiles.length} pasted WhatsApp screenshot(s) for OCR.`);
    }
  });

  const btnClearIngest = document.getElementById("btnClearIngest");
  if (btnClearIngest) {
    btnClearIngest.addEventListener("click", () => {
      queuedScreenshotFiles = [];
      if (imgInput) imgInput.value = "";
      document.getElementById("txtWhatsappInput").value = "";
      document.getElementById("ingestResultBox").hidden = true;
      updateScreenshotQueueUi();
    });
  }

  const readFileAsDataUrl = (file) => new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => {
      const rawUrl = String(reader.result || "");
      const img = new Image();
      img.onload = () => {
        if (img.width >= 900 || img.width <= 0) {
          resolve(rawUrl);
          return;
        }
        const scale = img.width < 420 ? 3 : 2;
        const c = document.createElement("canvas");
        c.width = img.width * scale;
        c.height = img.height * scale;
        const ctx = c.getContext("2d");
        ctx.imageSmoothingEnabled = true;
        ctx.imageSmoothingQuality = "high";
        ctx.drawImage(img, 0, 0, c.width, c.height);
        resolve(c.toDataURL("image/png"));
      };
      img.onerror = () => resolve(rawUrl);
      img.src = rawUrl;
    };
    reader.onerror = () => reject(new Error("Failed to read screenshot file"));
    reader.readAsDataURL(file);
  });

  // Auto-open ingest modal if launched via mobile PWA Web Share Target (?shared_text=...)
  const bootParams = new URLSearchParams(window.location.search);
  const sharedText = (bootParams.get("shared_text") || "").trim();
  if (sharedText) {
    document.getElementById("txtWhatsappInput").value = sharedText;
    ingestDialog.showModal();
  }

  document.getElementById("ingestForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const txtEl = document.getElementById("txtWhatsappInput");
    const raw = txtEl.value.trim();
    if (!raw && queuedScreenshotFiles.length === 0) {
      showToast("Please upload/paste a WhatsApp screenshot or paste message text.");
      return;
    }
    const submitBtn = document.getElementById("btnSubmitIngest");
    submitBtn.disabled = true;
    submitBtn.textContent = queuedScreenshotFiles.length > 0 ? "Running OCR & Retraining..." : "Parsing & Retraining...";
    try {
      let res;
      if (queuedScreenshotFiles.length > 0) {
        const b64Images = await Promise.all(queuedScreenshotFiles.map(readFileAsDataUrl));
        res = await fetch("/api/ingest-whatsapp-image", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ images: b64Images, ...getActiveArbFobParams(), active_variety: state.variety }),
        });
      } else {
        res = await fetch("/api/ingest-whatsapp", {
          method: "POST",
          headers: { "Content-Type": "application/json" },
          body: JSON.stringify({ text: raw, ...getActiveArbFobParams(), active_variety: state.variety }),
        });
      }
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      const data = await res.json();
      if (data.ocr_text) {
        txtEl.value = data.ocr_text;
      }
      queuedScreenshotFiles = [];
      if (imgInput) imgInput.value = "";
      updateScreenshotQueueUi();

      await applyUpdatedSnapshot(data.snapshot);
      const box = document.getElementById("ingestResultBox");
      const ing = data.ingestion;
      const sampleMandis = [...new Set((ing.sample_paddy || []).map((q) => q.mandi_name))];
      const mandiNote = sampleMandis.length ? ` (${sampleMandis.join(", ")})` : "";
      const dupNote = ing.duplicate_skipped ? " [Already ingested earlier — deduplicated]" : "";
      const cloudNote = ing.persisted_cloud ? " · Permanently saved to Cloud Storage" : " · Saved to SQLite";
      box.textContent = `Parsed ${ing.paddy_extracted} Mandi Paddy quotes${mandiNote} & ${ing.rice_extracted} Rice deals across [${(ing.affected_dates || []).join(", ") || "current window"}]${dupNote}${cloudNote}.`;
      box.hidden = false;
      showToast("WhatsApp rates ingested, persisted & forecasts updated!");
    } catch (err) {
      if (err?.name === "AbortError") return;
      showToast(`WhatsApp ingest failed: ${err.message}`);
    } finally {
      submitBtn.disabled = false;
      submitBtn.textContent = "Parse, Save & Retrain Forecasts";
    }
  });

  // Add Godown Stack
  document.getElementById("btnOpenAddLot").addEventListener("click", () => {
    addLotDialog.showModal();
  });

  document.getElementById("addLotForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const submitBtn = e.target.querySelector('button[type="submit"]');
    if (submitBtn) submitBtn.disabled = true;
    const payload = {
      ...getActiveArbFobParams(),
      active_variety: state.variety,
      lot_code: document.getElementById("lotCode").value,
      variety: document.getElementById("lotVariety").value,
      asset_type: document.getElementById("lotAssetType").value,
      mandi_origin: document.getElementById("lotOrigin").value,
      quantity_qtl: Number(document.getElementById("lotQty").value),
      buy_price_qtl: Number(document.getElementById("lotBuyPrice").value),
      buy_date: document.getElementById("lotBuyDate").value,
      moisture_pct: Number(document.getElementById("lotMoisture").value),
    };
    try {
      const res = await fetch("/api/lots", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });
      if (!res.ok) {
        throw new Error(await readErrorMessage(res));
      }
      const data = await res.json();
      state.snapshot.inventory_lots = data.inventory_lots;
      if (data.morning_brief) state.snapshot.morning_brief = data.morning_brief;
      if (data.morning_brief_by_variety) state.snapshot.morning_brief_by_variety = data.morning_brief_by_variety;
      if (data.export_netback_by_variety) applyExportNetbackByVariety(data.export_netback_by_variety);
      renderGodownInventory();
      renderMorningBrief();
      addLotDialog.close();
      showToast(`Saved stack ${payload.lot_code} and updated CC Carry analysis.`);
    } catch (err) {
      if (err?.name === "AbortError") return;
      showToast(`Failed to save godown stack: ${err.message}`);
    } finally {
      if (submitBtn) submitBtn.disabled = false;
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
