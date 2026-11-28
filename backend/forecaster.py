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

from .database import DB_PATH, get_connection, max_allowed_market_date
from .historical_scraper import days_until_next_ramadan, ramadan_restock_impulse
from .parser import MANDI_DIRECTORY


ASSET_LABELS = {
    "paddy_combine_up": "Combine Paddy (Western UP)",
    "rice_sella_up": "White / Creamy Sella Rice",
    "rice_golden_sella_up": "Golden Sella Rice",
}

REAL_DATA_SOURCES = frozenset({
    "whatsapp_direct",
    "whatsapp_bellwether_parity",
    "whatsapp_hath_spread_adjusted",
    "whatsapp_plus_sntc_verified",
    "live_api_verified",
    "historical_api_grounded",
})

SYNTHETIC_DATA_SOURCES = frozenset({
    "regime_backfill",
    "historical_regime_backfill",
})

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


def _solve_weighted_ridge_from_stats(
    W: float,
    S: List[float],
    Q: List[List[float]],
    R: List[float],
    Sy: float,
    l2_penalty: float,
) -> Tuple[List[float], List[float], List[float]]:
    """
    Exact standardized weighted Ridge solver using running sufficient statistics:
      W  = sum w_i
      S  = sum w_i x_i
      Q  = sum w_i x_i x_i^T
      R  = sum w_i x_i y_i
      Sy = sum w_i y_i
    Runs in O(p^3) per step regardless of sample size N.
    """
    p = len(S)
    means = [0.0] * p
    stds = [1.0] * p
    inv_w = 1.0 / max(1e-9, W)

    for j in range(1, p):
        m = S[j] * inv_w
        means[j] = m
        var = max(0.0, Q[j][j] * inv_w - m * m)
        stds[j] = math.sqrt(var) if var > 1e-9 else 1.0

    A = [[0.0] * p for _ in range(p)]
    b = [0.0] * p

    A[0][0] = W + 0.05 * l2_penalty
    b[0] = Sy

    for j in range(1, p):
        mj = means[j]
        sj = stds[j]
        b[j] = (R[j] - mj * Sy) / sj
        for k in range(j, p):
            mk = means[k]
            sk = stds[k]
            val = (Q[j][k] - mj * S[k] - mk * S[j] + W * mj * mk) / (sj * sk)
            if j == k:
                val += l2_penalty
            A[j][k] = val
            A[k][j] = val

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
            s_val = aug[i][p] - sum(aug[i][j] * w[j] for j in range(i + 1, p))
            w[i] = s_val / denom

    return w, means, stds


def _compute_confidence_tier(
    n_eval_real: int,
    skill_pct: float,
    emp_cov_pct: float,
    horizon_days: int,
    naive_rmse: Optional[float] = None,
) -> Tuple[str, str]:
    """
    Honest out-of-sample confidence tiering:
      - "Low" if n_eval_real < 15 OR skill_vs_naive_pct < 0 OR empirical_coverage_pct < 65% OR zero-variance series
      - "High" ONLY if n_eval_real >= 60 AND skill_vs_naive_pct >= 5.0 AND 68 <= empirical_coverage_pct <= 92
      - "Moderate" otherwise
    """
    if n_eval_real == 0:
        return (
            "Low",
            f"0 real OOS pairs at {horizon_days}D; using causal sigma_1d * sqrt({horizon_days}) conformal dispersion fallback.",
        )
    if naive_rmse is not None and naive_rmse <= 1e-6:
        return (
            "Low",
            f"Degenerate zero-variance series at {horizon_days}D (Naive RW RMSE=0); cannot validate predictive skill.",
        )
    if n_eval_real < 15 or skill_pct < 0.0 or emp_cov_pct < 65.0:
        reasons = []
        if n_eval_real < 15:
            reasons.append(f"limited real OOS sample (n={n_eval_real} < 15)")
        if skill_pct < 0.0:
            reasons.append(f"negative OOS skill vs Naive RW ({skill_pct:+.1f}%)")
        if emp_cov_pct < 65.0:
            reasons.append(f"low OOS coverage ({emp_cov_pct:.1f}% < 65%)")
        return (
            "Low",
            f"Honest Low confidence at {horizon_days}D: {', '.join(reasons)}; empirical coverage {emp_cov_pct:.1f}% across {n_eval_real} real OOS pairs.",
        )
    if n_eval_real >= 60 and skill_pct >= 5.0 and 68.0 <= emp_cov_pct <= 92.0:
        return (
            "High",
            f"High confidence at {horizon_days}D: {skill_pct:+.1f}% skill vs Naive RW and {emp_cov_pct:.1f}% OOS coverage over {n_eval_real} real pairs.",
        )
    return (
        "Moderate",
        f"Moderate confidence at {horizon_days}D: {skill_pct:+.1f}% skill vs Naive RW and {emp_cov_pct:.1f}% OOS coverage over {n_eval_real} real pairs (High requires n>=60 & skill>=+5%).",
    )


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

    # 6. Stationary 30-day USD/INR FX momentum (avoids non-stationary level extrapolation)
    fx_cushion = float(cur["usd_inr"]) - float(rows[max(0, idx - 30)]["usd_inr"])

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


def _empty_variety_fallback(variety: str) -> Dict[str, Any]:
    defaults_map = {
        "1718": {"paddy_combine_up": 4500.0, "rice_sella_up": 8850.0, "rice_golden_sella_up": 9550.0},
        "1121": {"paddy_combine_up": 5000.0, "rice_sella_up": 9550.0, "rice_golden_sella_up": 10500.0},
        "1509": {"paddy_combine_up": 4050.0, "rice_sella_up": 8450.0, "rice_golden_sella_up": 9250.0},
    }
    spots = defaults_map.get(variety, defaults_map["1718"])
    today_d = dt.date.today()
    today_str = today_d.isoformat()
    assets_out: Dict[str, Any] = {}
    for target_col, spot_price in spots.items():
        horizon_bt: Dict[int, Dict[str, Any]] = {}
        horizon_forecasts: Dict[int, Dict[str, Any]] = {}
        for h in HORIZON_GRID:
            q_h = round(max(45.0, 1.2816 * max(35.0, 0.015 * spot_price) * math.sqrt(h)), 1)
            p10 = round(spot_price - q_h, 1)
            p90 = round(spot_price + q_h, 1)
            tier, note = _compute_confidence_tier(0, 0.0, 80.0, h)
            horizon_bt[h] = {
                "horizon_days": h,
                "mape_pct": 0.0,
                "rmse_inr": 0.0,
                "model_rmse_inr": 0.0,
                "naive_rmse_inr": 0.0,
                "skill_vs_naive_pct": 0.0,
                "directional_accuracy_pct": 0.0,
                "empirical_coverage_pct": 80.0,
                "conformal_coverage_pct": 80.0,
                "nominal_coverage_pct": 80.0,
                "n_eval_real": 0,
                "n_eval_total": 0,
                "confidence_tier": tier,
                "confidence_note": note,
            }
            horizon_forecasts[h] = {
                "horizon_days": h,
                "target_date": (today_d + dt.timedelta(days=h)).isoformat(),
                "p10_bear": p10,
                "p50_base": spot_price,
                "p90_bull": p90,
                "delta_inr": 0.0,
                "delta_pct": 0.0,
                "point_inr": spot_price,
                "pct_change": 0.0,
                "p10_inr": p10,
                "p90_inr": p90,
                "band_half_width_inr": q_h,
                "naive_rmse_inr": 0.0,
                "model_rmse_inr": 0.0,
                "skill_vs_naive_pct": 0.0,
                "empirical_coverage_pct": 80.0,
                "n_eval_real": 0,
                "n_eval_total": 0,
            }
        q_90 = horizon_forecasts[90]["band_half_width_inr"]
        daily_curve = [
            {
                "day": d_step,
                "date": (today_d + dt.timedelta(days=d_step)).isoformat(),
                "p10": round(spot_price - q_90 * math.sqrt(d_step / 90.0), 1),
                "p50": spot_price,
                "p90": round(spot_price + q_90 * math.sqrt(d_step / 90.0), 1),
            }
            for d_step in range(1, 91)
        ]
        bt_14 = horizon_bt[14]
        backtest_out: Dict[str, Any] = {
            "horizon_days_primary": 14,
            "model_rmse_inr": 0.0,
            "rmse_inr": 0.0,
            "naive_rmse_inr": 0.0,
            "skill_vs_naive_pct": 0.0,
            "directional_accuracy_pct": 0.0,
            "empirical_coverage_pct": 80.0,
            "conformal_coverage_pct": 80.0,
            "nominal_coverage_pct": 80.0,
            "n_eval_real": 0,
            "n_eval_total": 0,
            "confidence_tier": bt_14["confidence_tier"],
            "confidence_note": bt_14["confidence_note"],
            "mape_pct": 0.0,
        }
        for hk in (7, 14, 30, 60, 90):
            backtest_out[f"{hk}d"] = horizon_bt[hk]
        drivers = [{"driver": "Insufficient Historical Rows (Fallback)", "impact_inr": 0.0}]
        assets_out[target_col] = {
            "asset_key": target_col,
            "label": ASSET_LABELS[target_col],
            "spot_price": spot_price,
            "spot_date": today_str,
            "change_7d_inr": 0.0,
            "change_7d_pct": 0.0,
            "change_30d_inr": 0.0,
            "change_30d_pct": 0.0,
            "horizons": {f"{h}d": horizon_forecasts[h] for h in (7, 14, 30, 60, 90)},
            "horizon_ladder": [horizon_forecasts[h] for h in HORIZON_GRID],
            "daily_forecast_curve": daily_curve,
            "drivers_30d": drivers,
            "drivers": drivers,
            "backtest": backtest_out,
            "backtest_curve_14d": [],
            "recommendation": {
                "verdict": "BUY ON MANDI DIPS" if target_col == "paddy_combine_up" else "BOOK EX-MILL PROFITS ON RALLIES",
                "rationale": "Insufficient historical data for walk-forward calibration; using baseline dispersion fallback.",
            },
        }
    return assets_out


def train_and_forecast_variety(rows: List[Dict[str, Any]], variety: str) -> Dict[str, Any]:
    """
    Runs strictly causal expanding/rolling walk-forward direct multi-horizon forecasting
    with Incremental Weighted Ridge, strictly prior real-data OOS shrinkage toward Naive RW,
    Adaptive Conformal Inference (ACI) + causal Bayesian sigma_1d * sqrt(h) dispersion fallback/floor,
    monotonic horizon coherence across [1, 7, 14, 30, 60, 90], and honest OOS backtest metrics.
    """
    if not rows:
        return _empty_variety_fallback(variety)
    n = len(rows)
    latest_row = rows[-1]
    latest_date = dt.date.fromisoformat(latest_row["series_date"])
    is_real = [str(r.get("data_source") or "") in REAL_DATA_SOURCES for r in rows]
    p_dim = len(FEATURE_NAMES)

    assets_out: Dict[str, Any] = {}

    for target_col in ("paddy_combine_up", "rice_sella_up", "rice_golden_sella_up"):
        spot_price = float(latest_row[target_col])
        prev_7d = float(rows[-8][target_col]) if n >= 8 else spot_price
        prev_30d = float(rows[-31][target_col]) if n >= 31 else spot_price

        # Strictly causal 1D real variance prefix sums
        sq1_real = [0.0] * n
        cnt1_real = [0] * n
        for i in range(1, n):
            sq1_real[i] = sq1_real[i - 1]
            cnt1_real[i] = cnt1_real[i - 1]
            if is_real[i] and is_real[i - 1]:
                d1 = float(rows[i][target_col]) - float(rows[i - 1][target_col])
                sq1_real[i] += d1 * d1
                cnt1_real[i] += 1

        d_live: Dict[int, float] = {}
        q_live_raw: Dict[int, float] = {}
        contribs_live: Dict[int, List[float]] = {}
        shrink_live: Dict[int, float] = {}
        horizon_bt: Dict[int, Dict[str, Any]] = {}
        backtest_series_14d: List[Dict[str, Any]] = []

        for h in HORIZON_GRID:
            feats = [build_feature_vector(rows, i, target_col, h) for i in range(n)]
            start_i = min(30, max(10, n // 5))
            end_i = n - h

            if end_i <= start_i + 5:
                prior_sig_last = 0.015 * spot_price
                sig_1d_last = math.sqrt(
                    (4.0 * prior_sig_last * prior_sig_last + (sq1_real[-1] if n > 0 else 0.0))
                    / (4.0 + (cnt1_real[-1] if n > 0 else 0))
                )
                d_live[h] = 0.0
                q_live_raw[h] = max(45.0, 1.2816 * max(35.0, sig_1d_last) * math.sqrt(h))
                contribs_live[h] = [0.0] * p_dim
                shrink_live[h] = 0.0
                tier, note = _compute_confidence_tier(0, 0.0, 80.0, h)
                horizon_bt[h] = {
                    "horizon_days": h,
                    "mape_pct": 0.0,
                    "rmse_inr": 0.0,
                    "model_rmse_inr": 0.0,
                    "naive_rmse_inr": 0.0,
                    "skill_vs_naive_pct": 0.0,
                    "directional_accuracy_pct": 0.0,
                    "empirical_coverage_pct": 80.0,
                    "conformal_coverage_pct": 80.0,
                    "nominal_coverage_pct": 80.0,
                    "n_eval_real": 0,
                    "n_eval_total": 0,
                    "confidence_tier": tier,
                    "confidence_note": note,
                }
                continue

            eval_start_s = min(
                max(start_i + min(30, max(5, (end_i - start_i) // 3)), n - 240),
                max(start_i + 1, end_i - 10),
            )

            W = 0.0
            Sy = 0.0
            S = [0.0] * p_dim
            R = [0.0] * p_dim
            Q = [[0.0] * p_dim for _ in range(p_dim)]

            next_train_j = start_i
            pending_by_target: Dict[int, List[Tuple[int, int, float, float, float, float, bool]]] = {}
            # realized_oos items: (k, t_k, d_raw_k, d_shrunk_k, y_act_k, err_k, q_k, is_r_k)
            realized_oos: List[Tuple[int, int, float, float, float, float, float, bool]] = []
            alpha_t = 0.20  # Target 80% nominal coverage (P10..P90)
            l2_pen = 80.0 + 2.0 * h

            d_live[h] = 0.0
            q_live_raw[h] = max(45.0, 1.2816 * max(35.0, 0.015 * spot_price) * math.sqrt(h))
            contribs_live[h] = [0.0] * p_dim
            shrink_live[h] = 0.10

            for s in range(start_i, n):
                # Step A: Unlock strictly causal training pairs (j + h <= s)
                while next_train_j + h <= s:
                    j = next_train_j
                    xj = feats[j]
                    yj = float(rows[j + h][target_col]) - float(rows[j][target_col])
                    wj = 3.0 if (is_real[j] and is_real[j + h]) else 1.0
                    W += wj
                    Sy += wj * yj
                    for a in range(p_dim):
                        xa = wj * xj[a]
                        S[a] += xa
                        R[a] += xa * yj
                        for b in range(a, p_dim):
                            Q[a][b] += xa * xj[b]
                    next_train_j += 1

                # Step B: Realize strictly prior OOS predictions whose target date <= s
                matured = pending_by_target.pop(s, None)
                if matured:
                    for k, t_k, d_raw_k, d_shrunk_k, y_act_k, q_k, is_r_k in matured:
                        err_k = abs(y_act_k - d_shrunk_k)
                        realized_oos.append((k, t_k, d_raw_k, d_shrunk_k, y_act_k, err_k, q_k, is_r_k))
                        if is_r_k:
                            miss = 1.0 if err_k > q_k else 0.0
                            alpha_t = max(0.03, min(0.45, alpha_t + 0.05 * (0.20 - miss)))

                # Step C: Fit Ridge from sufficient stats & emit causal prediction at origin s
                if (s >= eval_start_s and W >= 20.0) or s == n - 1:
                    prior_sig = 0.015 * float(rows[s][target_col])
                    sig_1d_s = math.sqrt(
                        (4.0 * prior_sig * prior_sig + sq1_real[s]) / (4.0 + cnt1_real[s])
                    )

                    if W >= 5.0:
                        for a in range(p_dim):
                            for b in range(a):
                                Q[a][b] = Q[b][a]
                        w_vec, means, stds = _solve_weighted_ridge_from_stats(W, S, Q, R, Sy, l2_pen)
                        d_raw, contribs_s = predict_ridge_one(feats[s], w_vec, means, stds)
                    else:
                        d_raw, contribs_s = 0.0, [0.0] * p_dim

                    cap = 2.2 * sig_1d_s * math.sqrt(h)
                    d_raw = max(-cap, min(cap, d_raw))

                    # Causal OOS shrinkage toward Naive RW using ONLY strictly prior real OOS pairs
                    real_oos_sub = [item for item in realized_oos if item[7]][-60:]
                    if len(real_oos_sub) >= 5:
                        num = sum(item[4] * item[2] for item in real_oos_sub)
                        den = sum(item[2] * item[2] for item in real_oos_sub) + 16.0 * (sig_1d_s * math.sqrt(h)) ** 2
                        shrink_w = max(0.05, min(0.85, num / den)) if den > 0.0 else 0.10
                    else:
                        shrink_w = 0.10
                    d_shrunk = shrink_w * d_raw

                    # Adaptive rolling conformal half-width q_s from strictly prior real OOS residuals
                    sig_floor = 1.2816 * max(35.0, sig_1d_s) * math.sqrt(h)
                    r_resids = [item[5] for item in real_oos_sub]
                    if len(r_resids) >= 8:
                        sr = sorted(r_resids)
                        idx_q = min(len(sr) - 1, max(0, int(math.ceil((1.0 - alpha_t) * (len(sr) + 1))) - 1))
                        q_s = max(45.0, sr[idx_q], 0.45 * sig_floor)
                    else:
                        q_s = max(45.0, sig_floor)

                    if s < end_i:
                        y_act_s = float(rows[s + h][target_col]) - float(rows[s][target_col])
                        is_r_s = bool(is_real[s] and is_real[s + h])
                        pending_by_target.setdefault(s + h, []).append(
                            (s, s + h, d_raw, d_shrunk, y_act_s, q_s, is_r_s)
                        )
                    if s == n - 1:
                        d_live[h] = d_shrunk
                        q_live_raw[h] = q_s
                        contribs_live[h] = contribs_s
                        shrink_live[h] = shrink_w

            # Aggregate honest OOS backtest metrics (prioritizing real-only pairs)
            real_eval = [item for item in realized_oos if item[7]]
            n_eval_real = len(real_eval)
            n_eval_total = len(realized_oos)
            eval_items = real_eval if n_eval_real >= 5 else realized_oos

            if eval_items:
                sq_errors = []
                naive_sq_errors = []
                pct_errors = []
                dir_hits = 0
                in_band_cnt = 0
                for k, _tk, _draw, d_sh, y_act, err_k, q_k, _isr in eval_items:
                    base_p = float(rows[k][target_col])
                    actual_p = base_p + y_act
                    sq_errors.append(err_k * err_k)
                    naive_sq_errors.append(y_act * y_act)
                    pct_errors.append(err_k / max(1.0, actual_p) * 100.0)
                    if (d_sh >= 0.0 and y_act >= 0.0) or (d_sh < 0.0 and y_act < 0.0):
                        dir_hits += 1
                    if err_k <= q_k:
                        in_band_cnt += 1

                m_cnt = len(eval_items)
                rmse = math.sqrt(sum(sq_errors) / m_cnt)
                naive_rmse = math.sqrt(sum(naive_sq_errors) / m_cnt)
                mape = sum(pct_errors) / m_cnt
                hit_rate = (dir_hits / m_cnt) * 100.0
                emp_cov_pct = round((in_band_cnt / m_cnt) * 100.0, 1)
                if naive_rmse <= 1e-6:
                    skill_pct = 0.0 if rmse <= 1e-6 else -100.0
                else:
                    skill_pct = round((1.0 - rmse / naive_rmse) * 100.0, 1)
            else:
                rmse = 0.0
                naive_rmse = 0.0
                mape = 0.0
                hit_rate = 0.0
                emp_cov_pct = 80.0
                skill_pct = 0.0

            tier, note = _compute_confidence_tier(
                n_eval_real,
                skill_pct,
                emp_cov_pct,
                h,
                naive_rmse=(naive_rmse if eval_items else None),
            )
            horizon_bt[h] = {
                "horizon_days": h,
                "mape_pct": round(mape, 2),
                "rmse_inr": round(rmse, 1),
                "model_rmse_inr": round(rmse, 1),
                "naive_rmse_inr": round(naive_rmse, 1),
                "skill_vs_naive_pct": skill_pct,
                "directional_accuracy_pct": round(hit_rate, 1),
                "empirical_coverage_pct": emp_cov_pct,
                "conformal_coverage_pct": emp_cov_pct,
                "nominal_coverage_pct": 80.0,
                "n_eval_real": n_eval_real,
                "n_eval_total": n_eval_total,
                "confidence_tier": tier,
                "confidence_note": note,
            }

            if h == 14:
                curve_src = real_eval if len(real_eval) >= 10 else realized_oos
                backtest_series_14d = [
                    {
                        "target_date": rows[item[1]]["series_date"],
                        "actual": round(float(rows[item[0]][target_col]) + item[4], 1),
                        "predicted": round(float(rows[item[0]][target_col]) + item[3], 1),
                        "naive": round(float(rows[item[0]][target_col]), 1),
                    }
                    for item in curve_src[-28:]
                ]

        # Monotonic horizon coherence across [1, 7, 14, 30, 60, 90]
        q_live: Dict[int, float] = {}
        prev_q = 45.0
        prev_h = 1
        for h in HORIZON_GRID:
            scaled_prev = prev_q * ((h / prev_h) ** 0.35) if h > prev_h else prev_q
            q_live[h] = round(max(45.0, q_live_raw[h], scaled_prev), 1)
            prev_q = q_live[h]
            prev_h = h

        horizon_forecasts: Dict[int, Dict[str, Any]] = {}
        for h in HORIZON_GRID:
            p50 = round(spot_price + d_live[h], 1)
            q_h = q_live[h]
            p10 = round(p50 - q_h, 1)
            p90 = round(p50 + q_h, 1)
            delta_inr = round(p50 - spot_price, 1)
            delta_pct = round((p50 - spot_price) / max(1.0, spot_price) * 100.0, 2)
            bt_h = horizon_bt[h]
            horizon_forecasts[h] = {
                "horizon_days": h,
                "target_date": (latest_date + dt.timedelta(days=h)).isoformat(),
                "p10_bear": p10,
                "p50_base": p50,
                "p90_bull": p90,
                "delta_inr": delta_inr,
                "delta_pct": delta_pct,
                "point_inr": p50,
                "pct_change": delta_pct,
                "p10_inr": p10,
                "p90_inr": p90,
                "band_half_width_inr": q_h,
                "naive_rmse_inr": bt_h["naive_rmse_inr"],
                "model_rmse_inr": bt_h["model_rmse_inr"],
                "skill_vs_naive_pct": bt_h["skill_vs_naive_pct"],
                "empirical_coverage_pct": bt_h["empirical_coverage_pct"],
                "n_eval_real": bt_h["n_eval_real"],
                "n_eval_total": bt_h["n_eval_total"],
            }

        # Reconciled 30D causal feature attribution
        p50_30 = horizon_forecasts[30]["p50_base"]
        c30 = [c * shrink_live.get(30, 0.1) for c in contribs_live.get(30, [0.0] * p_dim)]
        grouped = [
            ("Pre-Ramadan & Seasonal Export Cycle", c30[7] + c30[8] + c30[9]),
            ("Western UP Mandi Arrival Drop-Off", c30[6]),
            ("Haryana / Narela Lead-Lag Parity", c30[3]),
            ("Paddy-to-Sella Milling Cointegration", c30[4] + c30[5] * 0.35),
            ("USD/INR FX & Exporter Deal Pulse", c30[10] + c30[11]),
            ("Recent Price Momentum & Mean Reversion", c30[1] + c30[2]),
        ]
        raw_sum = sum(v for _, v in grouped)
        residual_intercept = (p50_30 - spot_price) - raw_sum
        grouped[0] = (grouped[0][0], grouped[0][1] + residual_intercept)
        primary_drivers_30d = [
            {"driver": name, "impact_inr": round(val, 1)}
            for name, val in sorted(grouped, key=lambda x: -abs(x[1]))
        ]
        rounded_diff = round((p50_30 - spot_price) - sum(d["impact_inr"] for d in primary_drivers_30d), 1)
        if abs(rounded_diff) > 0.0 and primary_drivers_30d:
            primary_drivers_30d[0]["impact_inr"] = round(primary_drivers_30d[0]["impact_inr"] + rounded_diff, 1)

        # Unified V1 + V2 backtest payload (anchored on 14D primary horizon + per-horizon sub-dicts)
        primary_bt = horizon_bt[14]
        backtest_out: Dict[str, Any] = {
            "horizon_days_primary": 14,
            "model_rmse_inr": primary_bt["model_rmse_inr"],
            "rmse_inr": primary_bt["rmse_inr"],
            "naive_rmse_inr": primary_bt["naive_rmse_inr"],
            "skill_vs_naive_pct": primary_bt["skill_vs_naive_pct"],
            "directional_accuracy_pct": primary_bt["directional_accuracy_pct"],
            "empirical_coverage_pct": primary_bt["empirical_coverage_pct"],
            "conformal_coverage_pct": primary_bt["conformal_coverage_pct"],
            "nominal_coverage_pct": 80.0,
            "n_eval_real": primary_bt["n_eval_real"],
            "n_eval_total": primary_bt["n_eval_total"],
            "confidence_tier": primary_bt["confidence_tier"],
            "confidence_note": primary_bt["confidence_note"],
            "mape_pct": primary_bt["mape_pct"],
        }
        for hk in (7, 14, 30, 60, 90):
            backtest_out[f"{hk}d"] = horizon_bt[hk]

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
            "change_7d_pct": round((spot_price - prev_7d) / max(1.0, prev_7d) * 100.0, 2),
            "change_30d_inr": round(spot_price - prev_30d, 1),
            "change_30d_pct": round((spot_price - prev_30d) / max(1.0, prev_30d) * 100.0, 2),
            "horizons": {f"{h}d": horizon_forecasts[h] for h in (7, 14, 30, 60, 90)},
            "horizon_ladder": [horizon_forecasts[h] for h in HORIZON_GRID],
            "daily_forecast_curve": daily_curve,
            "drivers_30d": primary_drivers_30d,
            "drivers": primary_drivers_30d,
            "backtest": backtest_out,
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
    Supports optional Sortex `rejection_pct` and custom `broken_rate` without altering V1 defaults.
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

    # Optional Sortex rejection (%) and custom broken realization (INR/kg or INR/qtl)
    rejection_pct = max(0.0, min(25.0, float(ov.get("rejection_pct", 0.0))))
    broken_rate_ov = ov.get("broken_rate")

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

        effective_head_kg = round(head_kg * (1.0 - rejection_pct / 100.0), 2)
        rejected_kg = max(0.0, head_kg - effective_head_kg)

        head_rev = effective_head_kg * (head_price / 100.0)
        rejection_rev = rejected_kg * (head_price * 0.28 / 100.0)

        if broken_rate_ov is None:
            tibar_rev = tibar_kg * (head_price * 0.68 / 100.0)
            dubar_rev = dubar_kg * (head_price * 0.51 / 100.0)
            mogra_rev = mogra_kg * (head_price * 0.36 / 100.0)
            brokens_total_rev = tibar_rev + dubar_rev + mogra_rev + rejection_rev
        else:
            br = max(0.0, float(broken_rate_ov))
            # Heuristic unit conversion: <=150 is treated as INR/kg (converted to INR/qtl); >150 as INR/qtl.
            br_qtl = br * 100.0 if br <= 150.0 else br
            brokens_total_rev = (tibar_kg + dubar_kg + mogra_kg) * (br_qtl / 100.0) + rejection_rev

        bran_rev = bran_kg * bran_rate_kg
        husk_rev = husk_kg * husk_rate_kg

        gross_rev_per_qtl_paddy = head_rev + brokens_total_rev + bran_rev + husk_rev
        proc_cost = float(ov.get(f"{mode_key}_proc_cost", m["processing_cost_qtl"]))
        total_cost_per_qtl_paddy = landed_paddy_qtl + proc_cost + bag_packaging_qtl + carry_cost_qtl

        net_margin_paddy = gross_rev_per_qtl_paddy - total_cost_per_qtl_paddy
        net_margin_pct = (
            (net_margin_paddy / total_cost_per_qtl_paddy) * 100.0
            if total_cost_per_qtl_paddy > 1e-6
            else 0.0
        )
        breakeven_head_rice = (
            (total_cost_per_qtl_paddy - (brokens_total_rev + bran_rev + husk_rev))
            / max(0.01, effective_head_kg)
            * 100.0
        )

        results[mode_key] = {
            "mode": "White / Creamy Sella" if mode_key == "sella" else "Golden Sella",
            "head_rice_price_qtl": round(head_price, 1),
            "head_rice_yield_kg": effective_head_kg,
            "total_rice_otr_kg": round(effective_head_kg + tibar_kg + dubar_kg + mogra_kg, 2),
            "landed_paddy_cost_qtl": round(landed_paddy_qtl, 1),
            "processing_plus_pack_qtl": round(proc_cost + bag_packaging_qtl, 1),
            "working_capital_carry_qtl": round(carry_cost_qtl, 1),
            "total_cost_per_qtl_paddy": round(total_cost_per_qtl_paddy, 1),
            "head_rice_rev": round(head_rev, 1),
            "brokens_rev": round(brokens_total_rev, 1),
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


def compute_reverse_export_parity(
    variety: str,
    paddy_price: float,
    sella_price: float,
    golden_price: float,
    usd_inr: float,
    target_fob_usd_mt: Optional[float] = None,
    port_freight_inr: float = 520.0,
    overrides: Optional[Dict[str, float]] = None,
) -> Dict[str, Any]:
    """
    Computes forward Mundra FOB implied parity ($/MT) AND exact reverse export parity:
    given target Mundra FOB ($/MT) and port logistics (INR/qtl), inverts the mill crush
    mass-balance to find the maximum safe combine paddy bid (INR/qtl) at breakeven.
    """
    cfg = DEFAULT_MILL_ECONOMICS[variety]
    ov = overrides or {}
    usd = max(1.0, float(usd_inr))
    freight_port = max(0.0, float(port_freight_inr))

    fob_sella_mt = round(((sella_price + freight_port) * 10.0) / usd, 1)
    fob_golden_mt = round(((golden_price + freight_port) * 10.0) / usd, 1)
    effective_target_fob = fob_golden_mt if target_fob_usd_mt is None else float(target_fob_usd_mt)
    implied_ex_mill_inr_qtl = max(0.0, (effective_target_fob * usd) / 10.0 - freight_port)

    moist_in = float(ov.get("moisture_pct", cfg["moisture_arrival_pct"]))
    moist_std = float(cfg["moisture_std_pct"])
    driage_loss_pct = max(0.0, (moist_in - moist_std) * 1.15)
    mandi_tax_pct = float(ov.get("mandi_tax_pct", 2.0))
    arthiya_pct = float(ov.get("arthiya_pct", 1.5))
    inward_freight_qtl = float(ov.get("freight_qtl", 42.0))
    bag_packaging_qtl = float(ov.get("packaging_qtl", 48.0))
    cc_interest_pa = float(ov.get("cc_interest_pa", 10.5))
    hold_months = float(ov.get("hold_months", 1.0))
    bran_rate_kg = float(ov.get("bran_rate_kg", 22.5))
    husk_rate_kg = float(ov.get("husk_rate_kg", 5.2))
    rejection_pct = max(0.0, min(25.0, float(ov.get("rejection_pct", 0.0))))
    broken_rate_ov = ov.get("broken_rate")

    tax_mult = 1.0 + (mandi_tax_pct + arthiya_pct) / 100.0
    carry_mult = (cc_interest_pa / 100.0) * (hold_months / 12.0)
    yield_scale = max(0.88, 1.0 - driage_loss_pct / 100.0)

    safe_bids: Dict[str, float] = {}
    for mode_key in ("sella", "golden_sella"):
        m = cfg[mode_key]
        head_kg = round(float(ov.get(f"{mode_key}_head_pct", m["head_rice_pct"])) * yield_scale, 2)
        tibar_kg = round(m["tibar_pct"] * yield_scale, 2)
        dubar_kg = round(m["dubar_pct"] * yield_scale, 2)
        mogra_kg = round(m["mogra_pct"] * yield_scale, 2)
        effective_head_kg = round(head_kg * (1.0 - rejection_pct / 100.0), 2)
        rejected_kg = max(0.0, head_kg - effective_head_kg)

        head_rev = effective_head_kg * (implied_ex_mill_inr_qtl / 100.0)
        rejection_rev = rejected_kg * (implied_ex_mill_inr_qtl * 0.28 / 100.0)
        if broken_rate_ov is None:
            brokens_rev = (
                tibar_kg * (implied_ex_mill_inr_qtl * 0.68 / 100.0)
                + dubar_kg * (implied_ex_mill_inr_qtl * 0.51 / 100.0)
                + mogra_kg * (implied_ex_mill_inr_qtl * 0.36 / 100.0)
                + rejection_rev
            )
        else:
            br = max(0.0, float(broken_rate_ov))
            # Heuristic unit conversion: <=150 is treated as INR/kg (converted to INR/qtl); >150 as INR/qtl.
            br_qtl = br * 100.0 if br <= 150.0 else br
            brokens_rev = (tibar_kg + dubar_kg + mogra_kg) * (br_qtl / 100.0) + rejection_rev

        byprod_rev = m["bran_pct"] * bran_rate_kg + m["husk_pct"] * husk_rate_kg
        gross_rev = head_rev + brokens_rev + byprod_rev
        proc_cost = float(ov.get(f"{mode_key}_proc_cost", m["processing_cost_qtl"]))
        fixed_non_paddy_cost = (
            inward_freight_qtl * (1.0 + carry_mult)
            + 12.0 * hold_months
            + proc_cost
            + bag_packaging_qtl
        )
        safe_bids[mode_key] = max(
            0.0,
            (gross_rev - fixed_non_paddy_cost) / max(1e-6, tax_mult * (1.0 + carry_mult)),
        )

    safe_bid_sella = round(safe_bids["sella"], 1)
    safe_bid_golden = round(safe_bids["golden_sella"], 1)
    max_safe_paddy_bid_inr = round(max(safe_bid_sella, safe_bid_golden), 1)
    headroom_inr = round(max_safe_paddy_bid_inr - float(paddy_price), 1)

    return {
        "usd_inr": round(usd, 2),
        "sella_fob_usd_mt": fob_sella_mt,
        "golden_fob_usd_mt": fob_golden_mt,
        "implied_fob_mundra_sella_usd_mt": round(fob_sella_mt, 0),
        "implied_fob_mundra_golden_usd_mt": round(fob_golden_mt, 0),
        "up_to_mundra_logistics_inr_qtl": round(freight_port, 1),
        "port_freight_inr": round(freight_port, 1),
        "target_fob_usd_mt": round(effective_target_fob, 1),
        "implied_ex_mill_inr_qtl": round(implied_ex_mill_inr_qtl, 1),
        "sella_max_safe_paddy_bid_inr": safe_bid_sella,
        "golden_max_safe_paddy_bid_inr": safe_bid_golden,
        "max_safe_paddy_bid_inr": max_safe_paddy_bid_inr,
        "headroom_inr": headroom_inr,
    }


def compute_mandi_arbitrage_table(
    conn: sqlite3.Connection,
    variety: str = "1718",
    mill_cluster: str = "aligarh",
    moisture_pct: float = 14.0,
    bardana_per_qtl: float = 0.0,
) -> List[Dict[str, Any]]:
    """
    Computes live Mill-Gate Landed Combine Paddy Cost across all active Western UP Mandis
    plus Bellwether Benchmarks (Narela, Najafgarh, Karnal, Taraori, Bundi, Amritsar),
    incorporating dry-basis moisture katoti (>14% FAQ driage penalty) and bardana bag charges.
    """
    if mill_cluster not in ("aligarh", "bulandshahr", "mathura", "bareilly"):
        mill_cluster = "aligarh"

    # Pull Western UP index series for mark-to-market basis adjustment of 2-14d old mandi prints
    idx_rows = conn.execute(
        "SELECT series_date, paddy_combine_up FROM daily_master_series WHERE variety = ? ORDER BY series_date ASC",
        (variety,),
    ).fetchall()
    idx_map = {r["series_date"]: float(r["paddy_combine_up"]) for r in idx_rows}
    latest_idx_date = idx_rows[-1]["series_date"] if idx_rows else dt.date.today().isoformat()
    latest_idx_val = idx_map.get(latest_idx_date, 4500.0)

    # Pull most recent quote per mandi within rolling 30-day active window relative to latest bounded quote
    max_quote_cap = max(latest_idx_date, max_allowed_market_date().isoformat())
    max_pq = conn.execute(
        "SELECT MAX(quote_date) AS md FROM paddy_quotes WHERE variety = ? AND quote_date <= ?",
        (variety, max_quote_cap),
    ).fetchone()
    window_start = (
        (dt.date.fromisoformat(max_pq["md"]) - dt.timedelta(days=30)).isoformat()
        if max_pq and max_pq["md"]
        else (dt.date.today() - dt.timedelta(days=30)).isoformat()
    )
    # Pull most recent quote per mandi (and generic-APMC tier) within rolling 30-day active window via index
    rows = conn.execute(
        """
        SELECT pq.*
        FROM paddy_quotes pq
        INNER JOIN (
            SELECT mandi_code,
                   (source = 'kisandeals_apmc_generic') AS is_gen,
                   MAX(quote_date) AS max_d
            FROM paddy_quotes
            WHERE variety = ? AND quote_date >= ? AND quote_date <= ?
            GROUP BY mandi_code, is_gen
        ) latest
        ON pq.mandi_code = latest.mandi_code
           AND (pq.source = 'kisandeals_apmc_generic') = latest.is_gen
           AND pq.quote_date = latest.max_d
        WHERE pq.variety = ?
        ORDER BY pq.is_western_up DESC, pq.quote_date DESC, pq.id DESC
        """,
        (variety, window_start, max_quote_cap, variety),
    ).fetchall()

    hath_discount = 310.0 if variety == "1718" else (325.0 if variety == "1121" else 335.0)
    excess_moisture = max(0.0, float(moisture_pct) - 14.0)
    driage_loss_pct = excess_moisture * 1.15
    bardana_inr = round(max(0.0, float(bardana_per_qtl)), 1)
    by_mandi: Dict[str, Dict[str, Any]] = {}
    chosen_rows: Dict[str, sqlite3.Row] = {}
    for r in rows:
        code = r["mandi_code"]
        if code not in MANDI_DIRECTORY:
            continue
        src = str(r["source"] or "")
        is_generic = src == "kisandeals_apmc_generic"
        if code not in chosen_rows:
            chosen_rows[code] = r
            continue
        cur = chosen_rows[code]
        cur_src = str(cur["source"] or "")
        cur_generic = cur_src == "kisandeals_apmc_generic"
        if cur_generic and not is_generic:
            # Prefer explicit variety quote if within 7 days of generic APMC fallback
            try:
                gap_d = (dt.date.fromisoformat(cur["quote_date"]) - dt.date.fromisoformat(r["quote_date"])).days
            except ValueError:
                gap_d = 99
            if gap_d <= 7:
                chosen_rows[code] = r
        elif r["quote_date"] == cur["quote_date"] and cur["harvest_type"] != "COMBINED" and r["harvest_type"] == "COMBINED":
            chosen_rows[code] = r

    for code, r in chosen_rows.items():
        meta = MANDI_DIRECTORY.get(code)
        if not meta:
            continue

        is_comb = r["harvest_type"] == "COMBINED"
        raw_quote = round(float(r["modal_price"]), 1)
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
        tax_inr = round(combine_modal * (tax_comm_pct / 100.0), 1)
        moisture_katoti_inr = round(combine_modal * (driage_loss_pct / 100.0), 1)
        landed_qtl = round(
            combine_modal * (1.0 + tax_comm_pct / 100.0) + freight_qtl + moisture_katoti_inr + bardana_inr,
            1,
        )

        by_mandi[code] = {
            "mandi_code": code,
            "mandi_name": meta["name"],
            "mandi": meta["name"],
            "district": meta["district"],
            "state": state,
            "is_western_up": bool(meta["is_western_up"]),
            "quote_date": r["quote_date"],
            "as_of_date": r["quote_date"],
            "raw_harvest_type": r["harvest_type"],
            "price_basis": "Direct Combine Boli" if is_comb else "Hath -> Combine Spread Parity",
            "raw_quote_inr": raw_quote,
            "combine_modal_qtl": combine_modal,
            "modal_inr": combine_modal,
            "min_price": round(float(r["min_price"]) - (0.0 if is_comb else hath_discount), 0),
            "max_price": round(float(r["max_price"]) - (0.0 if is_comb else hath_discount), 0),
            "arrival_bags": r["arrival_bags"] or 8500,
            "distance_km": dist_km,
            "dist_km": dist_km,
            "freight_hamali_qtl": freight_qtl,
            "freight_inr": freight_qtl,
            "mandi_tax_comm_pct": tax_comm_pct,
            "tax_inr": tax_inr,
            "moisture_katoti_inr": moisture_katoti_inr,
            "bardana_inr": bardana_inr,
            "landed_mill_gate_qtl": landed_qtl,
            "landed_inr": landed_qtl,
            "quality_note": r["quality_note"],
            "source": r["source"],
            "status": "live" if r["quote_date"] >= latest_idx_date else "recent",
        }

    items = list(by_mandi.values())
    up_landed = [x["landed_mill_gate_qtl"] for x in items if x["is_western_up"]]
    avg_up_landed = sum(up_landed) / len(up_landed) if up_landed else (items[0]["landed_mill_gate_qtl"] if items else 4500.0)

    for x in items:
        diff = round(x["landed_mill_gate_qtl"] - avg_up_landed, 1)
        x["vs_up_avg_inr"] = diff
        x["landed_vs_local_diff"] = diff
        if diff <= -60:
            x["arb_signal"] = "STRONG BUY POCKET"
        elif diff <= 15:
            x["arb_signal"] = "FAIR PARITY"
        else:
            x["arb_signal"] = "EXPENSIVE LANDED"

    items.sort(key=lambda d: (0 if d["is_western_up"] else 1, d["landed_mill_gate_qtl"]))
    return items


def compute_morning_brief(
    varieties_payload: Dict[str, Any],
    enriched_lots: List[Dict[str, Any]],
    selected_variety: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Produces a crisp 3-line Executive Morning Brief summarizing:
      1) Best procurement mandi pocket & Mundra FOB max safe paddy bid
      2) Optimal boiler line & 30D crush margin
      3) Working capital Hold-vs-Mill CC carry action & honest model confidence tier
    """
    pool_vars = [selected_variety] if selected_variety in varieties_payload else ["1718", "1121", "1509"]
    best_var = pool_vars[0] if pool_vars[0] in varieties_payload else "1718"
    best_row: Optional[Dict[str, Any]] = None
    best_score: Optional[Tuple[float, float]] = None

    for var in pool_vars:
        vd = varieties_payload.get(var)
        if not vd:
            continue
        arb = vd.get("mandi_arbitrage") or []
        candidates = [r for r in arb if r.get("is_western_up")] or arb
        for r in candidates:
            score = (float(r.get("vs_up_avg_inr", 0.0)), float(r.get("landed_mill_gate_qtl", 99999.0)))
            if best_score is None or score < best_score:
                best_score = score
                best_var = var
                best_row = r

    vd_best = varieties_payload[best_var]
    best_buy_mandi = str(best_row["mandi_name"]) if best_row else "Khair Mandi"
    best_buy_landed_inr = round(
        float(best_row["landed_mill_gate_qtl"])
        if best_row
        else float(vd_best["forecasts"]["paddy_combine_up"]["spot_price"]),
        1,
    )
    diff_val = float(best_row.get("vs_up_avg_inr", 0.0)) if best_row else 0.0

    cr = vd_best["crush"]["forward_30d_buy_today"]
    boiler_winner = str(cr["optimal_boiler_line"])
    boiler_edge_inr = round(float(cr["boiler_advantage_inr_qtl"]), 1)
    best_margin = max(
        float(cr["sella"]["net_margin_per_qtl_paddy"]),
        float(cr["golden_sella"]["net_margin_per_qtl_paddy"]),
    )

    if enriched_lots:
        top_lot = max(enriched_lots, key=lambda lt: float(lt.get("quantity_qtl", 0.0)))
        hold_vs_mill_action = str(top_lot["signal"])
        hold_vs_mill_edge_inr = round(float(top_lot["net_60d_hold_edge_qtl"]), 1)
    else:
        f_obj = vd_best["forecasts"]["paddy_combine_up"]
        spot_now = float(f_obj["spot_price"])
        pred_60d = float(f_obj["horizons"]["60d"]["p50_base"])
        future_60d_carry_qtl = round(spot_now * 0.105 * (60.0 / 365.0) + 0.40 * 60.0, 1)
        hold_vs_mill_edge_inr = round((pred_60d - spot_now) - future_60d_carry_qtl, 1)
        hold_vs_mill_action = "HOLD FOR 60D RALLY" if hold_vs_mill_edge_inr >= 35.0 else "MILL INTO GOLDEN SELLA"

    nb = vd_best.get("export_netback", {})
    max_safe_bid = float(nb.get("max_safe_paddy_bid_inr", best_buy_landed_inr))
    bt = vd_best["forecasts"]["paddy_combine_up"].get("backtest", {})
    bt_14 = bt.get("14d", bt) if isinstance(bt, dict) else {}
    conf_tier = str(bt_14.get("confidence_tier", "Low"))

    diff_str = f"{'-' if diff_val < 0 else '+'}₹{abs(diff_val):,.0f}"
    hold_edge_str = f"{'-' if hold_vs_mill_edge_inr < 0 else '+'}₹{abs(hold_vs_mill_edge_inr):,.0f}"

    summary_lines = [
        f"Procurement: Buy {best_var} Combine at {best_buy_mandi} (₹{best_buy_landed_inr:,.0f}/qtl landed, {diff_str} vs UP avg); Mundra FOB max safe bid ₹{max_safe_bid:,.0f}/qtl.",
        f"Milling: Run {boiler_winner} on {best_var} (+₹{boiler_edge_inr:,.0f}/qtl over alternate boiler; 30D crush margin ₹{best_margin:,.0f}/qtl paddy).",
        f"Working Capital: {hold_vs_mill_action} ({hold_edge_str}/qtl 60D net CC carry edge; {best_var} model confidence: {conf_tier}).",
    ]

    return {
        "best_buy_mandi": best_buy_mandi,
        "best_buy_variety": best_var,
        "best_buy_landed_inr": best_buy_landed_inr,
        "boiler_winner": boiler_winner,
        "boiler_edge_inr": boiler_edge_inr,
        "hold_vs_mill_action": hold_vs_mill_action,
        "hold_vs_mill_edge_inr": hold_vs_mill_edge_inr,
        "summary_lines": summary_lines,
    }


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

        usd_inr = float(rows[-1]["usd_inr"])
        export_netback = compute_reverse_export_parity(
            var,
            p_spot,
            s_spot,
            g_spot,
            usd_inr=usd_inr,
            target_fob_usd_mt=None,
            port_freight_inr=520.0,
        )
        arb_rows = compute_mandi_arbitrage_table(conn, var, mill_cluster)

        varieties_payload[var] = {
            "variety": var,
            "spot": {
                "paddy_combine_up": p_spot,
                "paddy_combine_bellwether": float(rows[-1]["paddy_combine_bellwether"]),
                "rice_sella_up": s_spot,
                "rice_golden_sella_up": g_spot,
                "as_of_date": rows[-1]["series_date"],
                "data_source": rows[-1]["data_source"],
            },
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
                "sella_margin_inr": crush_spot["sella"]["net_margin_per_qtl_paddy"],
                "golden_margin_inr": crush_spot["golden_sella"]["net_margin_per_qtl_paddy"],
                "recommended_product": crush_spot["optimal_boiler_line"],
                "margin_edge_inr": crush_spot["boiler_advantage_inr_qtl"],
                "export_netback": dict(export_netback),
            },
            "export_netback": export_netback,
            "mandi_arbitrage": arb_rows,
            "arbitrage": arb_rows,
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
    latest_market_date = max_date_row["md"] if max_date_row and max_date_row["md"] else dt.date.today().isoformat()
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

    morning_brief = compute_morning_brief(varieties_payload, enriched_lots)

    return {
        "generated_at": dt.datetime.now().isoformat(timespec="seconds"),
        "as_of_market_date": latest_market_date,
        "latest_market_date": latest_market_date,
        "mill_cluster": mill_cluster,
        "dataset_summary": totals,
        "morning_brief": morning_brief,
        "varieties": varieties_payload,
        "recent_deals": recent_deals,
        "market_events": events,
        "inventory_lots": enriched_lots,
    }
