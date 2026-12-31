"""Market-data layer. Everything Yahoo-specific lives here so the provider can be swapped later."""
import logging
import time
from datetime import date, datetime, timedelta, timezone

import pandas as pd
import yfinance as yf

from . import config, store, universe

log = logging.getLogger(__name__)


class RateLimited(Exception):
    pass


def _retry(fn, *args, tries=3, **kwargs):
    delay = 2.0
    for attempt in range(tries):
        try:
            return fn(*args, **kwargs)
        except Exception as e:  # yfinance raises a variety of types
            msg = str(e)
            limited = "Too Many Requests" in msg or "429" in msg or "RateLimit" in type(e).__name__
            if attempt == tries - 1:
                if limited:
                    raise RateLimited(msg) from e
                raise
            time.sleep(delay * (3 if limited else 1))
            delay *= 2


def risk_free_rate() -> float:
    """13-week T-bill yield (^IRX) as a decimal; falls back to a default."""
    try:
        h = yf.Ticker("^IRX").history(period="5d")
        if len(h):
            return float(h["Close"].dropna().iloc[-1]) / 100.0
    except Exception as e:
        log.warning("risk-free fetch failed: %s", e)
    return config.DEFAULT_RISK_FREE


def _to_date(v):
    if v is None:
        return None
    if isinstance(v, (list, tuple)):
        v = v[0] if v else None
        if v is None:
            return None
    if isinstance(v, datetime):
        return v.date()
    if isinstance(v, date):
        return v
    if isinstance(v, (int, float)):
        return datetime.fromtimestamp(v, tz=timezone.utc).date()
    try:
        return pd.Timestamp(v).date()
    except Exception:
        return None


def fetch_metadata(tk: yf.Ticker, symbol: str) -> dict:
    """Slow-changing data: name, sector, earnings & dividend dates, fundamentals. Cached ~daily."""
    fetched_at, cached = store.get_metadata(symbol)
    if cached and fetched_at and datetime.now(timezone.utc) - fetched_at < timedelta(hours=config.METADATA_MAX_AGE_HOURS):
        return cached

    info = _retry(lambda: tk.info) or {}
    time.sleep(config.REQUEST_DELAY_SEC)
    try:
        cal = _retry(lambda: tk.calendar) or {}
    except Exception:
        cal = {}
    time.sleep(config.REQUEST_DELAY_SEC)

    earnings = _to_date(cal.get("Earnings Date")) or _to_date(info.get("earningsTimestamp"))
    ex_div = _to_date(cal.get("Ex-Dividend Date")) or _to_date(info.get("exDividendDate"))
    meta = {
        "name": info.get("shortName") or info.get("longName") or symbol,
        "sector": info.get("sector"),
        "industry": info.get("industry"),
        "earnings_date": earnings.isoformat() if earnings else None,
        "ex_dividend_date": ex_div.isoformat() if ex_div else None,
        "dividend_per_share": info.get("lastDividendValue"),
        "dividend_yield": info.get("dividendYield"),
        "profit_margin": info.get("profitMargins"),
        "roe": info.get("returnOnEquity"),
        "revenue_growth": info.get("revenueGrowth"),
        "recommendation_mean": info.get("recommendationMean"),
        "beta": info.get("beta"),
        "market_cap": info.get("marketCap"),
    }
    store.save_metadata(symbol, meta)
    return meta


def fetch_ticker(symbol: str) -> dict:
    """Returns spot, 1y daily history, metadata and option chains for expirations in the scan window."""
    tk = yf.Ticker(universe.yahoo_symbol(symbol))
    hist = _retry(tk.history, period="1y", auto_adjust=False)
    if hist is None or hist.empty:
        raise ValueError(f"no price history for {symbol}")
    time.sleep(config.REQUEST_DELAY_SEC)

    meta = fetch_metadata(tk, symbol)

    try:
        spot = float(tk.fast_info["lastPrice"])
    except Exception:
        spot = float(hist["Close"].iloc[-1])
    prev_close = float(hist["Close"].iloc[-2]) if len(hist) > 1 else spot

    today = config.today_et()
    expirations = []
    for e in _retry(lambda: tk.options):
        d = date.fromisoformat(e)
        dte = (d - today).days
        if config.SCAN_DTE_MIN <= dte <= config.SCAN_DTE_MAX:
            expirations.append((e, dte))
    time.sleep(config.REQUEST_DELAY_SEC)

    chains = {}
    for e, dte in expirations:
        ch = _retry(tk.option_chain, e)
        chains[e] = {"dte": dte, "calls": ch.calls, "puts": ch.puts}
        time.sleep(config.REQUEST_DELAY_SEC)

    # ATM IV from the expiration nearest 30 DTE (for IV history / IV score). Uses all available expirations.
    atm_iv = None
    if chains:
        e30 = min(chains, key=lambda k: abs(chains[k]["dte"] - 30))
        atm_iv = _atm_iv(chains[e30], spot)

    return {
        "symbol": symbol, "spot": spot, "prev_close": prev_close, "history": hist,
        "meta": meta, "chains": chains, "atm_iv": atm_iv,
    }


def _atm_iv(chain: dict, spot: float):
    """Average of Yahoo IV for the call & put strikes nearest spot (sane values only)."""
    vals = []
    for side in ("calls", "puts"):
        df = chain[side]
        if df.empty:
            continue
        row = df.iloc[(df["strike"] - spot).abs().argsort()[:2]]
        for v in row["impliedVolatility"]:
            if 0.03 < v < 3:
                vals.append(float(v))
    return sum(vals) / len(vals) if vals else None
