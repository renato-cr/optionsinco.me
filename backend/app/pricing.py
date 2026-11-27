"""Black-Scholes-Merton helpers (continuous dividend yield). Yahoo gives no Greeks, so we derive them."""
import math

SQRT2 = math.sqrt(2.0)


def ncdf(x: float) -> float:
    return 0.5 * (1.0 + math.erf(x / SQRT2))


def _d1(S, K, T, r, q, sigma):
    return (math.log(S / K) + (r - q + 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))


def bs_price(S, K, T, r, q, sigma, kind):
    if T <= 0 or sigma <= 0:
        return max(0.0, S - K) if kind == "call" else max(0.0, K - S)
    d1 = _d1(S, K, T, r, q, sigma)
    d2 = d1 - sigma * math.sqrt(T)
    if kind == "call":
        return S * math.exp(-q * T) * ncdf(d1) - K * math.exp(-r * T) * ncdf(d2)
    return K * math.exp(-r * T) * ncdf(-d2) - S * math.exp(-q * T) * ncdf(-d1)


def delta(S, K, T, r, q, sigma, kind):
    d1 = _d1(S, K, T, r, q, sigma)
    if kind == "call":
        return math.exp(-q * T) * ncdf(d1)
    return -math.exp(-q * T) * ncdf(-d1)


def implied_vol(price, S, K, T, r, q, kind, lo=0.01, hi=4.0):
    """Bisection IV solver. Returns None when the price is outside no-arbitrage bounds."""
    if price is None or price <= 0 or T <= 0:
        return None
    intrinsic = max(0.0, S * math.exp(-q * T) - K * math.exp(-r * T)) if kind == "call" \
        else max(0.0, K * math.exp(-r * T) - S * math.exp(-q * T))
    if price < intrinsic - 1e-6:
        return None
    if bs_price(S, K, T, r, q, hi, kind) < price:
        return None
    for _ in range(80):
        mid = 0.5 * (lo + hi)
        if bs_price(S, K, T, r, q, mid, kind) > price:
            hi = mid
        else:
            lo = mid
        if hi - lo < 1e-5:
            break
    return 0.5 * (lo + hi)


def prob_above(S, B, T, r, q, sigma):
    """Risk-neutral probability the stock finishes above price level B (lognormal)."""
    if B <= 0:
        return 1.0
    if T <= 0 or sigma <= 0:
        return 1.0 if S > B else 0.0
    d2 = (math.log(S / B) + (r - q - 0.5 * sigma * sigma) * T) / (sigma * math.sqrt(T))
    return ncdf(d2)


def expected_move(S, sigma, T):
    return S * sigma * math.sqrt(T)
