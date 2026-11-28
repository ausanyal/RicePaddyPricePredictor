"""
Institutional Multi-Horizon Econometric + Gradient-Boosted Tree Forecasting,
Split Conformal Calibration, Walk-Forward Backtest & Basmati Milling Crush Engine.

Models 9 Core Western UP Target Series:
  Varieties: 1718, 1121, 1509
  Assets:
    - paddy_combine_up       (Combine-Harvested Mandi Paddy, Western UP Modal INR/Qtl)
    - rice_sella_up          (White / Creamy Sella Ex-Mill Western UP INR/Qtl)
    - rice_golden_sella_up   (Golden Sella Ex-Mill Western UP INR/Qtl)
"""

from __future__ import annotations

import datetime as dt
import math
import sqlite3
from collections import defaultdict
from typing import Any, Dict, List, Optional, Tuple

from .database import DB_PATH, get_connection
from .historical_scraper import days_until_next_ramadan, ramadan_restock_impulse
from .parser import MANDI_DIRECTORY


ASSET_LABELS = {
    "paddy_combine_up": "Combine Paddy (Western UP)",
    "rice_sella_up": "White / Creamy Sella Rice",
    "rice_golden_sella_up": "Golden Sella Rice",
}

# Default Mill Mass-Balance & Costing Parameters per Variety (100 kg Combine Paddy Input)
# Calibrated for a modern 4-6 TPH Sortex + Parboiling Sella Plant in Western UP
DEFAULT_MILL_ECONOMICS: Dict[str, Dict[str, Any]] = {
    "1718": {
        "moisture_arrival_pct": 15.8,
        "moisture_std_pct": 14.0,
        "sella": {
            "head_rice_pct": 45.5,
            "tibar_pct": 9.0,
            "dubar_pct": 5.5,
            "mogra_pct": 4.5,
            "bran_pct": 8.2,
            "husk_pct": 21.0,
            "processing_cost_qtl": 148.0,
        },
        "golden_sella": {
            "head_rice_pct": 46.8,
            "tibar_pct": 8.5,
            "dubar_pct": 5.2,
            "mogra_pct": 4.2,
            "bran_pct": 8.3,
            "husk_pct": 21.0,
            "processing_cost_qtl": 182.0,
        },
    },
    "1121": {
        "moisture_arrival_pct": 15.5,
        "moisture_std_pct": 14.0,
        "sella": {
            "head_rice_pct": 44.2,
            "tibar_pct": 9.5,
            "dubar_pct": 5.8,
            "mogra_pct": 4.8,
            "bran_pct": 8.0,
            "husk_pct": 21.2,
            "processing_cost_qtl": 155.0,
        },
        "golden_sella": {
            "head_rice_pct": 45.6,
            "tibar_pct": 9.0,
            "dubar_pct": 5.4,
            "mogra_pct": 4.4,
            "bran_pct": 8.2,
            "husk_pct": 21.2,
            "processing_cost_qtl": 190.0,
        },
    },
    "1509": {
        "moisture_arrival_pct": 16.4,
        "moisture_std_pct": 14.0,
        "sella": {
            "head_rice_pct": 46.0,
            "tibar_pct": 8.8,
            "dubar_pct": 5.5,
            "mogra_pct": 4.5,
            "bran_pct": 8.4,
            "husk_pct": 20.8,
            "processing_cost_qtl": 142.0,
        },
        "golden_sella": {
            "head_rice_pct": 47.2,
            "tibar_pct": 8.4,
            "dubar_pct": 5.2,
            "mogra_pct": 4.2,
            "bran_pct": 8.5,
            "husk_pct": 20.8,
            "processing_cost_qtl": 176.0,
        },
    },
}


# ---------- Pure-Python Exact Linear Algebra & Regression Primitives ----------

def solve_ridge_system(X: List[List[float]], y: List[float], l2_penalty: float = 4.0) -> Tuple[List[float], List[float], List[float]]:
    """
    Standardizes features (except intercept index 0) and solves (X^T X + lambda I) w = X^T y
    via Gaussian elimination with partial pivoting.
    Returns (weights, feature_means, feature_stds).
    """
    n = len(X)
    p = len(X[0])
    means = [0.0] * p
    stds = [1.0] * p

    for j in range(1, p):
        m = sum(X[i][j] for i in range(n)) / max(1, n)
        means[j] = m
        var = sum((X[i][j] - m) ** 2 for i in range(n)) / max(1, n)
        stds[j] = math.sqrt(var) if var > 1e-9 else 1.0

    Xs = [
        [1.0 if j == 0 else (X[i][j] - means[j]) / stds[j] for j in range(p)]
        for i in range(n)
    ]

    # Build normal equations A w = b
    A = [[0.0] * p for _ in range(p)]
    b = [0.0] * p
    for i in range(n):
        row = Xs[i]
        yi = y[i]
        for j in range(p):
            rj = row[j]
            b[j] += rj * yi
            for k in range(j, p):
                A[j][k] += rj * row[k]

    for j in range(p):
        for k in range(j):
            A[j][k] = A[k][j]
        if j > 0:
            A[j][j] += l2_penalty

    # Augmented matrix Gaussian elimination with partial pivoting
    aug = [A[i][:] + [b[i]] for i in range(p)]
    for col in range(p):
        piv = max(range(col, p), key=lambda r: abs(aug[r][col]))
        aug[col], aug[piv] = aug[piv], aug[col]
        denom = aug[col][col]
        if abs(denom) < 1e-12:
            continue
        for r in range(col + 1, p):
            factor = aug[r][col] / denom
            for c in range(col, p + 1):
                aug[r][c] -= factor * aug[col][c]

    w = [0.0] * p
    for i in range(p - 1, -1, -1):
        denom = aug[i][i]
        if abs(denom) < 1e-12:
            w[i] = 0.0
        else:
            s = aug[i][p] - sum(aug[i][j] * w[j] for j in range(i + 1, p))
            w[i] = s / denom

    return w, means, stds


def predict_ridge_one(x_raw: List[float], w: List[float], means: List[float], stds: List[float]) -> Tuple[float, List[float]]:
    contribs = [w[0]]
    total = w[0]
    for j in range(1, len(w)):
        z = (x_raw[j] - means[j]) / stds[j]
        c = w[j] * z
        contribs.append(c)
        total += c
    return total, contribs


class BoostedDepth2Ensemble:
    """
    Lightweight Pure-Python Gradient Boosted Depth-2 Regression Trees (GBDT)
    for capturing non-linear threshold interactions (e.g., low arrivals x pre-Ramadan rush).
    """

    def __init__(self, n_estimators: int = 24, lr: float = 0.14, min_leaf: int = 18):
        self.n_estimators = n_estimators
        self.lr = lr
        self.min_leaf = min_leaf
        self.base_val = 0.0
        self.trees: List[Dict[str, Any]] = []

    def _best_stump(self, X: List[List[float]], resid: List[float], idxs: List[int]) -> Optional[Dict[str, Any]]:
        if len(idxs) < 2 * self.min_leaf:
            return None
        p = len(X[0])
        total_sum = sum(resid[i] for i in idxs)
        n_tot = len(idxs)
        base_gain = (total_sum * total_sum) / n_tot
        best_gain = 0.0
        best: Optional[Dict[str, Any]] = None

        for j in range(1, p):
            pairs = sorted((X[i][j], resid[i], i) for i in idxs)
            # Single-pass O(N) prefix sum scan across candidate split points
            l_sum = 0.0
            step = max(1, (n_tot - 2 * self.min_leaf) // 10)
            eval_points = set(range(self.min_leaf - 1, n_tot - self.min_leaf, step))
            for pos in range(n_tot - 1):
                l_sum += pairs[pos][1]
                if pos not in eval_points:
                    continue
                if pairs[pos][0] == pairs[pos + 1][0]:
                    continue
                l_cnt = pos + 1
                r_cnt = n_tot - l_cnt
                r_sum = total_sum - l_sum
                gain = (l_sum * l_sum) / l_cnt + (r_sum * r_sum) / r_cnt - base_gain
                if gain > best_gain:
                    best_gain = gain
                    thr = pairs[pos][0]
                    best = {
                        "feat": j,
                        "thr": thr,
                        "left_idxs": [pairs[k][2] for k in range(l_cnt)],
                        "right_idxs": [pairs[k][2] for k in range(l_cnt, n_tot)],
                        "left_val": l_sum / l_cnt,
                        "right_val": r_sum / r_cnt,
                    }
        return best

    def fit(self, X: List[List[float]], y: List[float]) -> None:
        n = len(y)
        self.base_val = sum(y) / max(1, n)
        resid = [y[i] - self.base_val for i in range(n)]
        all_idxs = list(range(n))
        self.trees = []

        for _ in range(self.n_estimators):
            root = self._best_stump(X, resid, all_idxs)
            if not root:
                break
            left_sub = self._best_stump(X, resid, root["left_idxs"])
            right_sub = self._best_stump(X, resid, root["right_idxs"])
            tree = {
                "feat": root["feat"],
                "thr": root["thr"],
                "left": (
                    {"feat": left_sub["feat"], "thr": left_sub["thr"], "lv": left_sub["left_val"], "rv": left_sub["right_val"]}
                    if left_sub
                    else {"leaf": root["left_val"]}
                ),
                "right": (
                    {"feat": right_sub["feat"], "thr": right_sub["thr"], "lv": right_sub["left_val"], "rv": right_sub["right_val"]}
                    if right_sub
                    else {"leaf": root["right_val"]}
                ),
            }
            self.trees.append(tree)
            for i in range(n):
                pred_step = self._eval_tree(tree, X[i])
                resid[i] -= self.lr * pred_step

    @staticmethod
    def _eval_tree(tree: Dict[str, Any], x: List[float]) -> float:
        branch = tree["left"] if x[tree["feat"]] <= tree["thr"] else tree["right"]
        if "leaf" in branch:
            return branch["leaf"]
        return branch["lv"] if x[branch["feat"]] <= branch["thr"] else branch["rv"]

    def predict_one(self, x: List[float]) -> float:
        return self.base_val + self.lr * sum(self._eval_tree(t, x) for t in self.trees)


# ---------- Feature Engineering & Multi-Horizon Ensemble ----------

FEATURE_NAMES = [
    "Intercept",
    "Short-Term Momentum (7D)",
    "Medium-Term Trend (21D)",
    "Haryana/Narela Lead-Lag Spread",
    "Paddy-to-Sella VECM Crush Parity",
    "Golden-to-Creamy Sella Spread",
    "Western UP Mandi Arrival Pressure",
    "Pre-Ramadan Gulf Restocking Impulse",
    "Annual Kharif Harvest Cycle (Sin)",
    "Annual Kharif Harvest Cycle (Cos)",
    "USD/INR Export Realization Cushion",
    "Exporter Vyapar & Sentiment Pulse",
]


def build_feature_vector(rows: List[Dict[str, Any]], idx: int, target_col: str, horizon: int) -> List[float]:
    """
    Constructs strictly causal feature vector at index `idx` (using only <= idx data)
    plus deterministic calendar features known at `t + horizon` (e.g., Hijri Ramadan window & seasonal cycle).
    """
    cur = rows[idx]
    cur_p = float(cur[target_col])
    p_7 = float(rows[max(0, idx - 7)][target_col])
    p_21 = float(rows[max(0, idx - 21)][target_col])

    mom_7 = cur_p - p_7
    mom_21 = cur_p - p_21

    # 1. Bellwether Lead-Lag Spread (Haryana/Delhi minus Western UP Combine Paddy)
    # Normal equilibrium spread is ~155 INR/qtl; wider spread pulls UP prices UP!
    bell_spread = (float(cur["paddy_combine_bellwether"]) - float(cur["paddy_combine_up"])) - 155.0

    # 2. Physical Milling VECM Cointegration Error:
    # Fair Paddy = 0.46 * GoldenSella + ByProducts (~690) - Milling/MandiCosts (~310)
    fair_paddy = 0.465 * float(cur["rice_golden_sella_up"]) + 380.0
    vecm_gap = fair_paddy - float(cur["paddy_combine_up"])
    if target_col != "paddy_combine_up":
        # If predicting Rice, flip sign: high paddy relative to rice pushes rice UP
        vecm_gap = -vecm_gap

    # 3. Golden vs Creamy Sella Thermal Spread
    golden_spread = float(cur["rice_golden_sella_up"]) - float(cur["rice_sella_up"])

    # 4. Rolling 7d Western UP Arrival Pressure (in Lakh bags, inverted so drop in arrivals -> positive price lift)
    bags_7d = sum(float(rows[max(0, idx - k)]["up_arrival_bags"]) for k in range(7)) / 7.0
    arrival_pressure = -(bags_7d - 85000.0) / 100000.0

    # 5. Deterministic future calendar features at t + horizon (zero data leakage — calendar dates are known!)
    cur_date = dt.date.fromisoformat(cur["series_date"])
    fut_date = cur_date + dt.timedelta(days=horizon)
    ram_fut = ramadan_restock_impulse(fut_date)
    doy = fut_date.timetuple().tm_yday
    cyc_sin = math.sin(2.0 * math.pi * doy / 365.25)
    cyc_cos = math.cos(2.0 * math.pi * doy / 365.25)

    # 6. USD/INR relative to 3Y trend baseline (88.0)
    fx_cushion = float(cur["usd_inr"]) - 88.0

    # 7. Rolling 7d Exporter Vyapar + Broker Sentiment Pulse
    vyapar_7d = sum(float(rows[max(0, idx - k)]["exporter_deals"]) for k in range(7)) / 7.0
    sent_7d = sum(float(rows[max(0, idx - k)]["sentiment_index"]) for k in range(7)) / 7.0
    buyer_pulse = vyapar_7d * 0.4 + sent_7d * 1.5

    return [
        1.0,
        mom_7,
        mom_21,
        bell_spread,
        vecm_gap,
        golden_spread,
        arrival_pressure,
        ram_fut,
        cyc_sin,
        cyc_cos,
        fx_cushion,
        buyer_pulse,
    ]


HORIZON_GRID = [1, 7, 14, 30, 60, 90]


def train_and_forecast_variety(rows: List[Dict[str, Any]], variety: str) -> Dict[str, Any]:
    """
    Runs direct multi-horizon training, walk-forward backtesting (last 120 days out-of-sample),
    Split Conformal P10/P50/P90 interval calibration, and 90-day forward curve generation
    across Combine Paddy, Creamy Sella, and Golden Sella for a given Basmati variety.
    """
    n = len(rows)
    latest_row = rows[-1]
    latest_date = dt.date.fromisoformat(latest_row["series_date"])

    assets_out: Dict[str, Any] = {}

    for target_col in ("paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"):
        spot_price = float(latest_row[target_col])
        prev_7d = float(rows[-8][target_col]) if n >= 8 else spot_price
        prev_30d = float(rows[-31][target_col]) if n >= 31 else spot_price

        horizon_forecasts: Dict[int, Dict[str, Any]] = {}
        backtest_metrics: Dict[str, Any] = {}
        backtest_series_14d: List[Dict[str, Any]] = []
        primary_drivers_30d: List[Dict[str, Any]] = []

        for h in HORIZON_GRID:
            # Build supervised direct-forecasting pairs (idx -> idx + h), predicting delta y = P_{t+h} - P_t
            start_i = 30
            end_i = n - h
            X_all: List[List[float]] = []
            y_delta: List[float] = []
            pair_indices: List[int] = []

            for i in range(start_i, end_i):
                # Use stride 3 on smooth 2023-2025 historical regime backfill and stride 1 on high-frequency 2026 rows
                if i < end_i - 220 and (i % 3 != 0):
                    continue
                X_all.append(build_feature_vector(rows, i, target_col, h))
                y_delta.append(float(rows[i + h][target_col]) - float(rows[i][target_col]))
                pair_indices.append(i)

            # Walk-Forward Out-of-Sample Calibration Split (last 90 valid daily pairs strictly held out)
            cal_size = min(90, max(35, len(X_all) // 5))
            split_idx = len(X_all) - cal_size

            X_tr, y_tr = X_all[:split_idx], y_delta[:split_idx]
            X_cal, y_cal = X_all[split_idx:], y_delta[split_idx:]
            cal_row_idxs = pair_indices[split_idx:]

            # Fit Ridge HAR-X/VECM + GBDT on training split for genuine out-of-sample evaluation
            w_val, m_val, s_val = solve_ridge_system(X_tr, y_tr, l2_penalty=12.0)
            gbdt_val = BoostedDepth2Ensemble(n_estimators=12, lr=0.14, min_leaf=14)
            gbdt_val.fit(X_tr, y_tr)

            abs_resids: List[float] = []
            signed_resids: List[float] = []
            sq_errors: List[float] = []
            naive_sq_errors: List[float] = []
            pct_errors: List[float] = []
            dir_hits = 0

            for k, x_c in enumerate(X_cal):
                r_idx = cal_row_idxs[k]
                base_p = float(rows[r_idx][target_col])
                actual_p = base_p + y_cal[k]

                d_ridge, _ = predict_ridge_one(x_c, w_val, m_val, s_val)
                d_gbdt = gbdt_val.predict_one(x_c)
                # Seasonal same-window historical delta from 1 year & 2 years prior
                d_analog = 0.0
                if r_idx - 365 >= 0 and r_idx - 365 + h < n:
                    d_analog = float(rows[r_idx - 365 + h][target_col]) - float(rows[r_idx - 365][target_col])

                pred_delta = 0.52 * d_ridge + 0.30 * d_gbdt + 0.18 * d_analog
                pred_p = base_p + pred_delta

                err = actual_p - pred_p
                abs_resids.append(abs(err))
                signed_resids.append(err)
                sq_errors.append(err * err)
                naive_sq_errors.append((actual_p - base_p) ** 2)
                pct_errors.append(abs(err) / max(1.0, actual_p) * 100.0)
                if (pred_delta >= 0 and y_cal[k] >= 0) or (pred_delta < 0 and y_cal[k] < 0):
                    dir_hits += 1

                if h == 14 and k % 2 == 0:
                    backtest_series_14d.append({
                        "target_date": rows[r_idx + h]["series_date"],
                        "actual": round(actual_p, 1),
                        "predicted": round(pred_p, 1),
                        "naive": round(base_p, 1),
                    })

            # Conformal 80% interval quantile (P10 .. P90) from out-of-sample absolute residuals
            sorted_abs = sorted(abs_resids)
            q80_idx = min(len(sorted_abs) - 1, int(math.ceil(0.82 * (len(sorted_abs) + 1))) - 1)
            q_radius = max(45.0, sorted_abs[max(0, q80_idx)])

            if h in (7, 14, 30):
                rmse = math.sqrt(sum(sq_errors) / max(1, len(sq_errors)))
                naive_rmse = math.sqrt(sum(naive_sq_errors) / max(1, len(naive_sq_errors)))
                mape = sum(pct_errors) / max(1, len(pct_errors))
                hit_rate = (dir_hits / max(1, len(X_cal))) * 100.0
                in_band = sum(1 for e in abs_resids if e <= q_radius) / max(1, len(abs_resids)) * 100.0
                backtest_metrics[f"{h}d"] = {
                    "horizon_days": h,
                    "mape_pct": round(mape, 2),
                    "rmse_inr": round(rmse, 1),
                    "naive_rmse_inr": round(naive_rmse, 1),
                    "skill_vs_naive_pct": round((1.0 - rmse / max(1.0, naive_rmse)) * 100.0, 1),
                    "directional_accuracy_pct": round(hit_rate, 1),
                    "conformal_coverage_pct": round(in_band, 1),
                }

            # Refit on 100% of available history up to Today for live forward prediction
            w_full, m_full, s_full = solve_ridge_system(X_all, y_delta, l2_penalty=12.0)
            gbdt_full = BoostedDepth2Ensemble(n_estimators=14, lr=0.14, min_leaf=16)
            gbdt_full.fit(X_all, y_delta)

            x_now = build_feature_vector(rows, n - 1, target_col, h)
            d_ridge_now, contribs_now = predict_ridge_one(x_now, w_full, m_full, s_full)
            d_gbdt_now = gbdt_full.predict_one(x_now)

            # Multi-year post-Nov analog trajectory (2023, 2024, 2025 Dec-Feb behavior)
            analog_deltas = []
            for yr_back in (1, 2, 3):
                idx_past = (n - 1) - 365 * yr_back
                if 0 <= idx_past and idx_past + h < n:
                    analog_deltas.append(float(rows[idx_past + h][target_col]) - float(rows[idx_past][target_col]))
            d_analog_now = sum(analog_deltas) / len(analog_deltas) if analog_deltas else d_ridge_now

            ensemble_delta = 0.50 * d_ridge_now + 0.30 * d_gbdt_now + 0.20 * d_analog_now
            p50 = round(spot_price + ensemble_delta, 1)
            p10 = round(p50 - q_radius, 1)
            p90 = round(p50 + q_radius, 1)

            horizon_forecasts[h] = {
                "horizon_days": h,
                "target_date": (latest_date + dt.timedelta(days=h)).isoformat(),
                "p10_bear": p10,
                "p50_base": p50,
                "p90_bull": p90,
                "delta_inr": round(p50 - spot_price, 1),
                "delta_pct": round((p50 - spot_price) / spot_price * 100.0, 2),
            }

            # Capture exact INR/Qtl feature attribution at key 30-day decision horizon
            if h == 30:
                grouped = [
                    ("Pre-Ramadan & Seasonal Export Cycle", contribs_now[7] + contribs_now[8] + contribs_now[9] + 0.20 * d_analog_now),
                    ("Western UP Mandi Arrival Drop-Off", contribs_now[6]),
                    ("Haryana / Narela Lead-Lag Parity", contribs_now[3]),
                    ("Paddy-to-Sella Milling Cointegration", contribs_now[4] + contribs_now[5] * 0.35),
                    ("USD/INR FX & Exporter Deal Pulse", contribs_now[10] + contribs_now[11]),
                    ("Recent Price Momentum & GBDT Non-Linearity", contribs_now[1] + contribs_now[2] + 0.30 * (d_gbdt_now - d_ridge_now)),
                ]
                # Rescale slightly so driver bars + baseline drift sum cleanly to exact 30d delta_inr
                raw_sum = sum(v for _, v in grouped)
                residual_intercept = (p50 - spot_price) - raw_sum
                grouped[0] = (grouped[0][0], grouped[0][1] + residual_intercept)
                primary_drivers_30d = [
                    {"driver": name, "impact_inr": round(val, 1)}
                    for name, val in sorted(grouped, key=lambda x: -abs(x[1]))
                ]

        # Interpolate smooth daily 1..90 day trajectory from HORIZON_GRID knots
        daily_curve: List[Dict[str, Any]] = []
        knots = [(0, spot_price, spot_price, spot_price)] + [
            (h, horizon_forecasts[h]["p10_bear"], horizon_forecasts[h]["p50_base"], horizon_forecasts[h]["p90_bull"])
            for h in HORIZON_GRID
        ]
        for day_step in range(1, 91):
            for ki in range(len(knots) - 1):
                h0, b0, m0, u0 = knots[ki]
                h1, b1, m1, u1 = knots[ki + 1]
                if h0 <= day_step <= h1:
                    w = (day_step - h0) / max(1, h1 - h0)
                    daily_curve.append({
                        "day": day_step,
                        "date": (latest_date + dt.timedelta(days=day_step)).isoformat(),
                        "p10": round(b0 + (b1 - b0) * w, 1),
                        "p50": round(m0 + (m1 - m0) * w, 1),
                        "p90": round(u0 + (u1 - u0) * w, 1),
                    })
                    break

        # Actionable Miller Recommendation Logic (factoring ~0.88%/month CC working capital cost)
        chg_30_pct = horizon_forecasts[30]["delta_pct"]
        chg_60_pct = horizon_forecasts[60]["delta_pct"]
        if target_col == "paddy_combine_up":
            if chg_30_pct >= 2.2 or chg_60_pct >= 3.8:
                action = "ACCUMULATE PADDY NOW"
                rationale = f"30D/60D upside (+{chg_30_pct}% / +{chg_60_pct}%) decisively beats 10.5% CC carry (~0.88%/mo) as UP mandi arrivals taper ahead of pre-Ramadan export loading."
            elif chg_30_pct <= -1.2:
                action = "WAIT / STAGGER BIDS"
                rationale = f"Short-term mandi supply pressure indicates softer entry ({chg_30_pct}% over 30D); bid selectively on low-moisture (<15%) lots."
            else:
                action = "BUY ON MANDI DIPS"
                rationale = f"Range-bound to firm bias (+{chg_30_pct}% 30D); prioritize cheap landed pockets in Khair, Jahangirabad & Dibai."
        else:
            carry_60d_pct = 1.95  # ~10.5% CC interest + godown storage for 2 months
            if chg_60_pct > carry_60d_pct + 0.8:
                action = "HOLD FOR WINTER / RAMADAN RALLY"
                rationale = f"Predicted 60D appreciation (+{chg_60_pct}%) exceeds 2-month CC interest + storage (~{carry_60d_pct}%)."
            else:
                action = "BOOK EX-MILL PROFITS ON RALLIES"
                rationale = f"60D upside (+{chg_60_pct}%) barely covers 2-month bank CC carry (~{carry_60d_pct}%); rotate working capital faster."

        assets_out[target_col] = {
            "asset_key": target_col,
            "label": ASSET_LABELS[target_col],
            "spot_price": spot_price,
            "spot_date": latest_row["series_date"],
            "change_7d_inr": round(spot_price - prev_7d, 1),
            "change_7d_pct": round((spot_price - prev_7d) / prev_7d * 100.0, 2),
            "change_30d_inr": round(spot_price - prev_30d, 1),
            "change_30d_pct": round((spot_price - prev_30d) / prev_30d * 100.0, 2),
            "horizons": {f"{h}d": horizon_forecasts[h] for h in (7, 14, 30, 60, 90)},
            "daily_forecast_curve": daily_curve,
            "drivers_30d": primary_drivers_30d,
            "backtest": backtest_metrics,
            "backtest_curve_14d": backtest_series_14d[-28:],
            "recommendation": {
                "verdict": action,
                "rationale": rationale,
            },
        }

    return assets_out


def compute_crush_margin(
    variety: str,
    paddy_price: float,
    sella_price: float,
    golden_price: float,
    overrides: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Calculates full Western UP Rice Mill Mass-Balance & Net Crush Margin (INR per Quintal of Paddy
    AND INR per Quintal of Head Rice) for both Creamy/White Sella and Golden Sella lines.
    """
    cfg = DEFAULT_MILL_ECONOMICS[variety]
    ov = overrides or {}

    moist_in = float(ov.get("moisture_pct", cfg["moisture_arrival_pct"]))
    moist_std = float(cfg["moisture_std_pct"])
    driage_loss_pct = max(0.0, (moist_in - moist_std) * 1.15)

    mandi_tax_pct = float(ov.get("mandi_tax_pct", 2.0))       # UP Mandi Shulk 1.5% + Gau-vansh cess 0.5%
    arthiya_pct = float(ov.get("arthiya_pct", 1.5))           # Commission / dami
    inward_freight_qtl = float(ov.get("freight_qtl", 42.0))   # Mandi-to-mill gate + hamali
    bag_packaging_qtl = float(ov.get("packaging_qtl", 48.0))
    cc_interest_pa = float(ov.get("cc_interest_pa", 10.5))
    hold_months = float(ov.get("hold_months", 1.0))

    # By-product rates (INR / kg)
    bran_rate_kg = float(ov.get("bran_rate_kg", 22.5))
    husk_rate_kg = float(ov.get("husk_rate_kg", 5.2))

    landed_paddy_qtl = (
        paddy_price * (1.0 + (mandi_tax_pct + arthiya_pct) / 100.0)
        + inward_freight_qtl
    )
    # Effective dry-adjusted input cost for 100 kg arrived paddy
    carry_cost_qtl = landed_paddy_qtl * (cc_interest_pa / 100.0) * (hold_months / 12.0) + 12.0 * hold_months

    results = {}
    for mode_key, head_price in (("sella", sella_price), ("golden_sella", golden_price)):
        m = cfg[mode_key]
        # Adjust yields slightly if moisture exceeds standard
        yield_scale = max(0.88, 1.0 - driage_loss_pct / 100.0)
        head_kg = round(float(ov.get(f"{mode_key}_head_pct", m["head_rice_pct"])) * yield_scale, 2)
        tibar_kg = round(m["tibar_pct"] * yield_scale, 2)
        dubar_kg = round(m["dubar_pct"] * yield_scale, 2)
        mogra_kg = round(m["mogra_pct"] * yield_scale, 2)
        bran_kg = m["bran_pct"]
        husk_kg = m["husk_pct"]

        # Commercial broken realization relative to Head Rice price
        head_rev = head_kg * (head_price / 100.0)
        tibar_rev = tibar_kg * (head_price * 0.68 / 100.0)
        dubar_rev = dubar_kg * (head_price * 0.51 / 100.0)
        mogra_rev = mogra_kg * (head_price * 0.36 / 100.0)
        bran_rev = bran_kg * bran_rate_kg
        husk_rev = husk_kg * husk_rate_kg

        gross_rev_per_qtl_paddy = head_rev + tibar_rev + dubar_rev + mogra_rev + bran_rev + husk_rev
        proc_cost = float(ov.get(f"{mode_key}_proc_cost", m["processing_cost_qtl"]))
        total_cost_per_qtl_paddy = landed_paddy_qtl + proc_cost + bag_packaging_qtl + carry_cost_qtl

        net_margin_paddy = gross_rev_per_qtl_paddy - total_cost_per_qtl_paddy
        net_margin_pct = (net_margin_paddy / total_cost_per_qtl_paddy) * 100.0
        breakeven_head_rice = (
            (total_cost_per_qtl_paddy - (tibar_rev + dubar_rev + mogra_rev + bran_rev + husk_rev))
            / max(0.01, head_kg)
            * 100.0
        )

        results[mode_key] = {
            "mode": "White / Creamy Sella" if mode_key == "sella" else "Golden Sella",
            "head_rice_price_qtl": round(head_price, 1),
            "head_rice_yield_kg": head_kg,
            "total_rice_otr_kg": round(head_kg + tibar_kg + dubar_kg + mogra_kg, 2),
            "landed_paddy_cost_qtl": round(landed_paddy_qtl, 1),
            "processing_plus_pack_qtl": round(proc_cost + bag_packaging_qtl, 1),
            "working_capital_carry_qtl": round(carry_cost_qtl, 1),
            "total_cost_per_qtl_paddy": round(total_cost_per_qtl_paddy, 1),
            "head_rice_rev": round(head_rev, 1),
            "brokens_rev": round(tibar_rev + dubar_rev + mogra_rev, 1),
            "byproduct_bran_husk_rev": round(bran_rev + husk_rev, 1),
            "gross_realization_qtl_paddy": round(gross_rev_per_qtl_paddy, 1),
            "net_margin_per_qtl_paddy": round(net_margin_paddy, 1),
            "net_margin_pct": round(net_margin_pct, 2),
            "breakeven_rice_price_qtl": round(breakeven_head_rice, 1),
            "profit_per_1000_qtl_lakh": round((net_margin_paddy * 1000.0) / 100000.0, 2),
        }

    winner = "golden_sella" if results["golden_sella"]["net_margin_per_qtl_paddy"] >= results["sella"]["net_margin_per_qtl_paddy"] else "sella"
    edge = abs(results["golden_sella"]["net_margin_per_qtl_paddy"] - results["sella"]["net_margin_per_qtl_paddy"])

    return {
        "variety": variety,
        "paddy_input_qtl": round(paddy_price, 1),
        "sella": results["sella"],
        "golden_sella": results["golden_sella"],
        "optimal_boiler_line": results[winner]["mode"],
        "boiler_advantage_inr_qtl": round(edge, 1),
    }


def compute_mandi_arbitrage_table(
    conn: sqlite3.Connection,
    variety: str = "1718",
    mill_cluster: str = "aligarh",
) -> List[Dict[str, Any]]:
    """
    Computes live Mill-Gate Landed Combine Paddy Cost across all active Western UP Mandis
    plus Bellwether Benchmarks (Narela, Najafgarh, Karnal, Taraori, Bundi, Amritsar).
    """
    if mill_cluster not in ("aligarh", "bulandshahr", "mathura", "bareilly"):
        mill_cluster = "aligarh"

    # Pull Western UP index series for mark-to-market basis adjustment of 2-14d old mandi prints
    idx_rows = conn.execute(
        "SELECT series_date, paddy_combine_up FROM daily_master_series WHERE variety = ? ORDER BY series_date ASC",
        (variety,),
    ).fetchall()
    idx_map = {r["series_date"]: float(r["paddy_combine_up"]) for r in idx_rows}
    latest_idx_date = idx_rows[-1]["series_date"] if idx_rows else "2026-11-27"
    latest_idx_val = idx_map.get(latest_idx_date, 4500.0)

    # Pull most recent quote per mandi within active recent window (since 2026-11-01)
    rows = conn.execute(
        """
        SELECT pq.*
        FROM paddy_quotes pq
        INNER JOIN (
            SELECT mandi_code, MAX(quote_date) AS max_d
            FROM paddy_quotes
            WHERE variety = ? AND quote_date >= '2026-11-01'
            GROUP BY mandi_code
        ) latest
        ON pq.mandi_code = latest.mandi_code AND pq.quote_date = latest.max_d
        WHERE pq.variety = ?
        ORDER BY pq.is_western_up DESC, pq.quote_date DESC
        """,
        (variety, variety),
    ).fetchall()

    hath_discount = 310.0 if variety == "1718" else (325.0 if variety == "1121" else 335.0)
    by_mandi: Dict[str, Dict[str, Any]] = {}

    for r in rows:
        code = r["mandi_code"]
        meta = MANDI_DIRECTORY.get(code)
        if not meta:
            continue
        if code in by_mandi and by_mandi[code]["raw_harvest_type"] == "COMBINED" and r["harvest_type"] != "COMBINED":
            continue

        is_comb = r["harvest_type"] == "COMBINED"
        raw_comb = float(r["modal_price"]) if is_comb else round(float(r["modal_price"]) - hath_discount, 1)
        # Mark-to-market basis adjustment if quote is >1 day prior to latest session
        q_date = r["quote_date"]
        ref_idx = idx_map.get(q_date, latest_idx_val)
        basis_drift = (latest_idx_val - ref_idx) * 0.85 if q_date < latest_idx_date else 0.0
        combine_modal = round(raw_comb + basis_drift, 1)
        dist_km = meta["dist_km"].get(mill_cluster, 120)
        # Realistic North India 25-ton / 10-wheeler truck paddy freight + loading/unloading hamali (INR/qtl)
        freight_qtl = round(22.0 + dist_km * 0.42, 1)
        # State Mandi Fee + Arthiya Dami (%)
        state = r["state"]
        tax_comm_pct = 3.5 if state == "UP" else (4.0 if state in ("HR", "PB") else 3.2)
        landed_qtl = round(combine_modal * (1.0 + tax_comm_pct / 100.0) + freight_qtl, 1)

        by_mandi[code] = {
            "mandi_code": code,
            "mandi_name": meta["name"],
            "district": meta["district"],
            "state": state,
            "is_western_up": bool(meta["is_western_up"]),
            "quote_date": r["quote_date"],
            "raw_harvest_type": r["harvest_type"],
            "price_basis": "Direct Combine Boli" if is_comb else "Hath -> Combine Spread Parity",
            "combine_modal_qtl": combine_modal,
            "min_price": round(float(r["min_price"]) - (0.0 if is_comb else hath_discount), 0),
            "max_price": round(float(r["max_price"]) - (0.0 if is_comb else hath_discount), 0),
            "arrival_bags": r["arrival_bags"] or 8500,
            "distance_km": dist_km,
            "freight_hamali_qtl": freight_qtl,
            "mandi_tax_comm_pct": tax_comm_pct,
            "landed_mill_gate_qtl": landed_qtl,
            "quality_note": r["quality_note"],
        }

    items = list(by_mandi.values())
    up_landed = [x["landed_mill_gate_qtl"] for x in items if x["is_western_up"]]
    avg_up_landed = sum(up_landed) / len(up_landed) if up_landed else (items[0]["landed_mill_gate_qtl"] if items else 4500.0)

    for x in items:
        diff = round(x["landed_mill_gate_qtl"] - avg_up_landed, 1)
        x["vs_up_avg_inr"] = diff
        if diff <= -60:
            x["arb_signal"] = "STRONG BUY POCKET"
        elif diff <= 15:
            x["arb_signal"] = "FAIR PARITY"
        else:
            x["arb_signal"] = "EXPENSIVE LANDED"

    items.sort(key=lambda d: (0 if d["is_western_up"] else 1, d["landed_mill_gate_qtl"]))
    return items


def build_full_intelligence_snapshot(mill_cluster: str = "aligarh", db_path: str = DB_PATH) -> Dict[str, Any]:
    """
    Master payload powering the Basmati Intelligence Web Terminal.
    """
    conn = get_connection(db_path)
    varieties_payload: Dict[str, Any] = {}

    for var in ("1718", "1121", "1509"):
        rows = [
            dict(r)
            for r in conn.execute(
                "SELECT * FROM daily_master_series WHERE variety = ? ORDER BY series_date ASC",
                (var,),
            ).fetchall()
        ]
        forecasts = train_and_forecast_variety(rows, var)

        p_spot = forecasts["paddy_combine_up"]["spot_price"]
        s_spot = forecasts["rice_sella_up"]["spot_price"]
        g_spot = forecasts["rice_golden_sella_up"]["spot_price"]

        p_30 = forecasts["paddy_combine_up"]["horizons"]["30d"]["p50_base"]
        s_30 = forecasts["rice_sella_up"]["horizons"]["30d"]["p50_base"]
        g_30 = forecasts["rice_golden_sella_up"]["horizons"]["30d"]["p50_base"]

        s_60 = forecasts["rice_sella_up"]["horizons"]["60d"]["p50_base"]
        g_60 = forecasts["rice_golden_sella_up"]["horizons"]["60d"]["p50_base"]

        crush_spot = compute_crush_margin(var, p_spot, s_spot, g_spot, {"hold_months": 0.25})
        crush_forward_30d = compute_crush_margin(var, p_spot, s_30, g_30, {"hold_months": 1.0})
        crush_forward_60d = compute_crush_margin(var, p_spot, s_60, g_60, {"hold_months": 2.0})

        # Export FOB Mundra Netback Parity Check
        usd_inr = float(rows[-1]["usd_inr"])
        # Inland container haulage from Western UP (ICD Dadri/Aligarh -> Mundra Port) + CHA + export bags ~ INR 520/qtl
        fob_golden_mt = round(((g_spot + 520.0) * 10.0) / usd_inr, 0)
        fob_sella_mt = round(((s_spot + 520.0) * 10.0) / usd_inr, 0)

        varieties_payload[var] = {
            "variety": var,
            "history": [
                {
                    "date": r["series_date"],
                    "paddy_combine_up": r["paddy_combine_up"],
                    "paddy_bellwether": r["paddy_combine_bellwether"],
                    "rice_sella_up": r["rice_sella_up"],
                    "rice_golden_sella_up": r["rice_golden_sella_up"],
                    "up_arrival_bags": r["up_arrival_bags"],
                    "exporter_deals": r["exporter_deals"],
                    "usd_inr": r["usd_inr"],
                    "source": r["data_source"],
                }
                for r in rows
            ],
            "forecasts": forecasts,
            "crush": {
                "spot": crush_spot,
                "forward_30d_buy_today": crush_forward_30d,
                "forward_60d_buy_today": crush_forward_60d,
                "default_params": DEFAULT_MILL_ECONOMICS[var],
            },
            "export_netback": {
                "usd_inr": usd_inr,
                "implied_fob_mundra_sella_usd_mt": fob_sella_mt,
                "implied_fob_mundra_golden_usd_mt": fob_golden_mt,
                "up_to_mundra_logistics_inr_qtl": 520.0,
            },
            "mandi_arbitrage": compute_mandi_arbitrage_table(conn, var, mill_cluster),
        }

    # Recent confirmed Exporter Deals ("KE VYAPAR HUYE")
    recent_deals = [
        dict(r)
        for r in conn.execute(
            """
            SELECT quote_date, origin_region, destination, variety, grade, mid_price,
                   kett_whiteness, buyer_names, tonnage_mt, is_confirmed_deal
            FROM rice_quotes
            WHERE variety IN ('1718', '1121', '1509')
            ORDER BY quote_date DESC, is_confirmed_deal DESC, id DESC
            LIMIT 45
            """
        ).fetchall()
    ]

    events = [
        dict(r)
        for r in conn.execute(
            "SELECT * FROM market_events ORDER BY event_date DESC, id DESC LIMIT 25"
        ).fetchall()
    ]

    lots = [
        dict(r)
        for r in conn.execute("SELECT * FROM inventory_lots ORDER BY id DESC").fetchall()
    ]
    # Enrich each godown lot with live valuation, accrued CC interest, and 60D Hold-vs-Sell signal
    max_date_row = conn.execute("SELECT MAX(series_date) AS md FROM daily_master_series").fetchone()
    latest_market_date = max_date_row["md"] if max_date_row and max_date_row["md"] else "2026-11-27"
    today_d = dt.date.fromisoformat(latest_market_date)
    enriched_lots = []
    for lt in lots:
        var = lt["variety"] if lt["variety"] in varieties_payload else "1718"
        atype = lt["asset_type"]
        col_map = {
            "paddy_combine": "paddy_combine_up",
            "rice_sella": "rice_sella_up",
            "rice_golden_sella": "rice_golden_sella_up",
        }
        f_key = col_map.get(atype, "paddy_combine_up")
        f_obj = varieties_payload[var]["forecasts"][f_key]
        spot_now = f_obj["spot_price"]
        pred_60d = f_obj["horizons"]["60d"]["p50_base"]

        try:
            b_date = dt.date.fromisoformat(lt["buy_date"])
        except ValueError:
            b_date = today_d - dt.timedelta(days=15)
        days_held = max(1, (today_d - b_date).days)
        buy_p = float(lt["buy_price_qtl"])
        qty = float(lt["quantity_qtl"])

        # Accrued bank CC interest (10.5% p.a.) + godown storage (INR 0.40/qtl/day)
        accrued_carry_qtl = round(buy_p * 0.105 * (days_held / 365.0) + 0.40 * days_held, 1)
        future_60d_carry_qtl = round(spot_now * 0.105 * (60.0 / 365.0) + 0.40 * 60.0, 1)
        expected_60d_gain_qtl = round(pred_60d - spot_now, 1)

        unrealized_net_qtl = round(spot_now - buy_p - accrued_carry_qtl, 1)
        unrealized_total_lakh = round((unrealized_net_qtl * qty) / 100000.0, 2)

        hold_edge = round(expected_60d_gain_qtl - future_60d_carry_qtl, 1)
        lot_signal = "HOLD FOR 60D RALLY" if hold_edge >= 35.0 else ("MILL INTO GOLDEN SELLA" if atype == "paddy_combine" else "LIQUIDATE & ROTATE CC")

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

    totals = {
        "paddy_quotes_parsed": conn.execute("SELECT COUNT(*) AS c FROM paddy_quotes").fetchone()["c"],
        "rice_quotes_parsed": conn.execute("SELECT COUNT(*) AS c FROM rice_quotes").fetchone()["c"],
        "up_mandis_tracked": conn.execute("SELECT COUNT(DISTINCT mandi_code) AS c FROM paddy_quotes WHERE is_western_up = 1").fetchone()["c"],
        "master_days": conn.execute("SELECT COUNT(DISTINCT series_date) AS c FROM daily_master_series").fetchone()["c"],
        "days_to_ramadan_2027": days_until_next_ramadan(today_d),
    }
    conn.close()

    return {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "as_of_market_date": latest_market_date,
        "mill_cluster": mill_cluster,
        "dataset_summary": totals,
        "varieties": varieties_payload,
        "recent_deals": recent_deals,
        "market_events": events,
        "inventory_lots": enriched_lots,
    }
