"""Price-history indicators used for the trend/technical fit of each strategy, plus the IV Score."""
import math

import numpy as np
import pandas as pd

from . import config


def compute(hist: pd.DataFrame, spot: float) -> dict:
    close = hist["Close"].dropna()
    high = hist["High"].dropna()
    low = hist["Low"].dropna()

    def sma(n):
        return float(close.tail(n).mean()) if len(close) >= n else float(close.mean())

    sma20, sma50, sma200 = sma(20), sma(50), sma(200)
    sma50_series = close.rolling(50).mean().dropna()
    slope50 = float(sma50_series.iloc[-1] / sma50_series.iloc[-21] - 1) if len(sma50_series) > 21 else 0.0

    delta = close.diff()
    gain = delta.clip(lower=0).ewm(alpha=1 / 14, adjust=False).mean()
    loss = (-delta.clip(upper=0)).ewm(alpha=1 / 14, adjust=False).mean()
    rs = gain.iloc[-1] / loss.iloc[-1] if loss.iloc[-1] > 0 else float("inf")
    rsi = 100 - 100 / (1 + rs) if math.isfinite(rs) else 100.0

    hi60, lo60 = float(high.tail(60).max()), float(low.tail(60).min())
    range_pos = (spot - lo60) / (hi60 - lo60) if hi60 > lo60 else 0.5

    logret = np.log(close / close.shift(1)).dropna()
    hv20_series = logret.rolling(20).std().dropna() * math.sqrt(252)
    hv20 = float(hv20_series.iloc[-1]) if len(hv20_series) else None

    if len(close) < config.MIN_CHART_DAYS:
        trend = "new"  # too little history for the 50/200-day comparison to mean anything
    elif sma50 > sma200 and spot > sma50:
        trend = "up"
    elif sma50 < sma200 and spot < sma50:
        trend = "down"
    elif abs(slope50) < 0.015:
        trend = "sideways"
    else:
        trend = "mixed"

    return {
        "sma20": sma20, "sma50": sma50, "sma200": sma200, "slope50": slope50, "rsi": float(rsi),
        "high60": hi60, "low60": lo60, "range_pos": float(min(1, max(0, range_pos))),
        "high52": float(high.max()), "low52": float(low.min()),
        "days": len(close), "hv20": hv20, "hv20_series": hv20_series.tolist(), "trend": trend,
    }


def lin(x, zero, full):
    """Linear 0..1 ramp; works for descending ramps too (zero > full)."""
    if zero == full:
        return 1.0 if x >= full else 0.0
    t = (x - zero) / (full - zero)
    return float(min(1.0, max(0.0, t)))


def iv_score(atm_iv, tech: dict, own_history: list[float]) -> dict:
    """0–100. Uses our own IV history once ≥60 daily points exist (true IV percentile),
    otherwise a proxy: IV vs. the 1-year distribution of 20-day realized vol, blended with IV/HV."""
    if atm_iv is None:
        return {"value": None, "method": "unavailable"}
    if len(own_history) >= 60:
        below = sum(1 for v in own_history if v < atm_iv)
        return {"value": round(100 * below / len(own_history)), "method": f"IV percentile over {len(own_history)} days"}
    hv = tech.get("hv20_series") or []
    hv_now = tech.get("hv20")
    if not hv or not hv_now:
        return {"value": None, "method": "unavailable"}
    pct = sum(1 for v in hv if v < atm_iv) / len(hv)
    ratio = atm_iv / hv_now if hv_now > 0 else 1.0
    ratio_score = lin(ratio, 0.8, 1.5)
    # IV usually sits above realized vol, so the percentile alone skews high; blend and compress.
    value = 100 * (0.5 * (pct ** 1.5) + 0.5 * ratio_score)
    return {"value": round(value), "method": "estimated from IV vs realized volatility", "iv_hv_ratio": round(ratio, 2)}


def technical_fit(strategy: str, spot: float, t: dict) -> tuple[float, str]:
    """0..1 fit of the current chart to the preferred chart setup for each strategy, with a short reason."""
    above200 = spot > t["sma200"]
    rsi, pos, slope = t["rsi"], t["range_pos"], t["slope50"]

    if strategy == "cc":
        s = (0.4 if above200 else 0.15) + 0.35 * lin(rsi, 45, 70) + 0.25 * lin(pos, 0.3, 0.9)
        why = f"{'Above' if above200 else 'Below'} 200-day SMA; RSI {rsi:.0f}; {pos:.0%} of 60-day range (covered calls favour an extended stock near resistance)"
    elif strategy == "csp":
        s = (0.4 if above200 else 0.1) + 0.35 * lin(rsi, 65, 35) + 0.25 * lin(pos, 0.7, 0.1)
        why = f"{'Above' if above200 else 'Below'} 200-day SMA; RSI {rsi:.0f}; {pos:.0%} of 60-day range (cash-secured puts favour a pullback toward support)"
    elif strategy == "bps":
        s = 0.3 * (spot > t["sma50"]) + 0.3 * (t["sma50"] > t["sma200"]) + 0.2 * lin(slope, -0.01, 0.03) + 0.2 * lin(rsi, 75, 60)
        why = f"Trend {t['trend']}; 50-day slope {slope:+.1%}; RSI {rsi:.0f} (bull put spreads favour an uptrend that is not overbought)"
    elif strategy == "bcs":
        s = 0.3 * (spot < t["sma50"]) + 0.3 * (t["sma50"] < t["sma200"]) + 0.2 * lin(slope, 0.01, -0.03) + 0.2 * lin(rsi, 25, 40)
        why = f"Trend {t['trend']}; 50-day slope {slope:+.1%}; RSI {rsi:.0f} (bear call spreads favour a downtrend that is not oversold)"
    else:  # ic
        s = 0.4 * lin(abs(slope), 0.05, 0.01) + 0.3 * (1 - 2 * abs(pos - 0.5)) + 0.3 * lin(abs(rsi - 50), 20, 8)
        why = f"50-day slope {slope:+.1%}; {pos:.0%} of 60-day range; RSI {rsi:.0f} (iron condors favour a flat, mid-range stock)"
    s = float(min(1, max(0, s)))
    if t["days"] < config.MIN_CHART_DAYS:
        s = min(s, config.NEW_LISTING_FIT)
        why = f"Only {t['days']} days of price history, too few to judge the chart; RSI {rsi:.0f}. Score held at neutral or below"
    return s, why
