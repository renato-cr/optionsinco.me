"""Refresh pipeline: fetch -> cache raw -> indicators -> score -> store. One ticker failing never stops the run.

`refresh` pulls fresh data from Yahoo. `rescore` re-runs only the scoring on the last cached fetch (seconds,
no network) so scoring/config changes can be applied without re-pulling the feed."""
import logging
import pickle
import threading
from datetime import date

from . import config, fetcher, store, strategies, technicals, universe
from .technicals import lin

log = logging.getLogger(__name__)
_running = threading.Lock()
progress = {"running": False, "done": 0, "total": 0, "current": None, "universe": None, "kind": None}
RAW_DIR = config.DATA_DIR / "raw"


# ----------------------------------------------------------------------------- raw cache
def _raw_path(symbol):
    return RAW_DIR / f"{symbol}.pkl"


def save_raw(raw: dict):
    RAW_DIR.mkdir(parents=True, exist_ok=True)
    tmp = _raw_path(raw["symbol"]).with_suffix(".tmp")
    with open(tmp, "wb") as f:
        pickle.dump(raw, f, protocol=pickle.HIGHEST_PROTOCOL)
    tmp.replace(_raw_path(raw["symbol"]))


def load_raw(symbol):
    p = _raw_path(symbol)
    if not p.exists():
        return None
    with open(p, "rb") as f:  # our own file, written by save_raw
        return pickle.load(f)


# ----------------------------------------------------------------------------- scoring
def _div_yield(meta):
    dy = meta.get("dividend_yield") or 0
    return dy / 100 if dy > 0.2 else dy  # yfinance reports percent in recent versions


def _atm_iv_solved(raw, rf, q):
    """ATM IV from our own solver on the expiration nearest 30 DTE (falls back to Yahoo's figure)."""
    if not raw["chains"]:
        return raw["atm_iv"]
    exp = min(raw["chains"], key=lambda k: abs(raw["chains"][k]["dte"] - 30))
    ch = raw["chains"][exp]
    T = ch["dte"] / 365.0
    vals = []
    for side in ("calls", "puts"):
        rows, _ = strategies.build_rows(ch[side], side, raw["spot"], T, rf, q)
        rows.sort(key=lambda r: abs(r["strike"] - raw["spot"]))
        vals += [r["iv"] for r in rows[:2]]
    return sum(vals) / len(vals) if vals else raw["atm_iv"]


def fetch_symbol(symbol: str, rf: float) -> dict:
    """Network step: pull from Yahoo, record today's ATM IV, cache the raw snapshot."""
    raw = fetcher.fetch_ticker(symbol)
    raw["rf"] = rf
    raw["fetched_at"] = store.now_iso()
    raw["atm_iv_solved"] = _atm_iv_solved(raw, rf, _div_yield(raw["meta"]))
    if raw["atm_iv_solved"]:
        store.record_iv(symbol, config.today_et().isoformat(), raw["atm_iv_solved"])
    save_raw(raw)
    return raw


def score_raw(raw: dict) -> dict:
    """Pure scoring step: everything shown on the site, computed from one raw snapshot."""
    symbol, rf, S = raw["symbol"], raw["rf"], raw["spot"]
    tech = technicals.compute(raw["history"], S)
    atm_iv = raw.get("atm_iv_solved")
    ivs = technicals.iv_score(atm_iv, tech, store.iv_history(symbol))
    iv_val = ivs["value"]
    iv_fit = 0.5 if iv_val is None else lin(iv_val, config.IV_SCORE_ZERO, config.IV_SCORE_FULL)
    iv_detail = (f"IV {atm_iv:.0%} · IV Score {iv_val} vs target {config.IV_SCORE_FULL}+ ({ivs['method']})" if iv_val is not None
                 else "IV Score unavailable")

    cards, _ = strategies.evaluate(raw, rf, tech, ivs, iv_fit, iv_detail)

    strat_out = {}
    for s in config.STRATEGY_ORDER:
        lst = cards[s]
        best = max(lst, key=lambda c: (c["score"], c["raw_score"])) if lst else None
        counts = {c: sum(1 for x in lst if x["color"] == c) for c in ("green", "yellow", "red")}
        strat_out[s] = {
            "light": best["color"] if best else "red",
            "best_score": best["score"] if best else 0,
            "counts": counts,
            "chart_fit": round(technicals.technical_fit(s, S, tech)[0], 2),
            "best": None if not best else {
                "description": best["description"], "dte": best["dte"], "score": best["score"],
                "annualized_yield": best["metrics"].get("annualized_yield"), "pop": best["metrics"].get("pop"),
            },
            "cards": lst,
        }

    meta = raw["meta"]
    tech_out = {k: (round(v, 4) if isinstance(v, float) else v) for k, v in tech.items() if k != "hv20_series"}
    return {
        "symbol": symbol, "name": meta.get("name"), "sector": meta.get("sector"), "industry": meta.get("industry"),
        "spot": round(S, 2), "change_pct": round(S / raw["prev_close"] - 1, 4) if raw["prev_close"] else None,
        "earnings_date": meta.get("earnings_date"), "ex_dividend_date": meta.get("ex_dividend_date"),
        "dividend_yield": meta.get("dividend_yield"), "atm_iv": round(atm_iv, 4) if atm_iv else None,
        "iv_score": iv_val, "iv_method": ivs["method"], "technicals": tech_out,
        "expirations": [{"date": e, "dte": c["dte"]} for e, c in raw["chains"].items()],
        "risk_free": rf, "updated_at": raw["fetched_at"], "scored_at": store.now_iso(), "strategies": strat_out,
    }


def analyze_symbol(symbol: str, rf: float) -> dict:
    return score_raw(fetch_symbol(symbol, rf))


# ----------------------------------------------------------------------------- runs
def _run(universe_name, kind, work, symbols=None):
    if not _running.acquire(blocking=False):
        return {"status": "already-running"}
    try:
        symbols = symbols or universe.tickers_for(universe_name)
        progress.update(running=True, done=0, total=len(symbols), current=None, universe=universe_name, kind=kind)
        run_id = store.start_run(universe_name)
        ok = failed = skipped = 0
        errors = []
        ctx = {}
        for sym in symbols:
            progress["current"] = sym
            try:
                result = work(sym, ctx)
                if result is None:
                    skipped += 1
                else:
                    store.save_result(universe_name, sym, run_id, result)
                    ok += 1
            except fetcher.RateLimited as e:
                failed += 1
                errors.append(f"{sym}: rate limited")
                log.warning("rate limited at %s — stopping run early: %s", sym, e)
                break
            except Exception as e:
                failed += 1
                errors.append(f"{sym}: {e}")
                log.exception("%s failed for %s", kind, sym)
            progress["done"] += 1
        status = "ok" if failed == 0 else ("partial" if ok else "failed")
        note = f"{kind}" + (f"; {skipped} not cached yet" if skipped else "") + ("; " + "; ".join(errors) if errors else "")
        store.finish_run(run_id, status, ok, failed, note[:2000])
        return {"status": status, "kind": kind, "ok": ok, "failed": failed, "skipped": skipped, "errors": errors}
    finally:
        progress.update(running=False, current=None)
        _running.release()


def refresh(universe_name: str = "main", symbols=None) -> dict:
    """Pull fresh data from Yahoo and score it."""
    def work(sym, ctx):
        if "rf" not in ctx:
            ctx["rf"] = fetcher.risk_free_rate()
        return analyze_symbol(sym, ctx["rf"])
    return _run(universe_name, "refresh", work, symbols)


def rescore(universe_name: str = "main", symbols=None) -> dict:
    """Re-score the last cached fetch (no network). Tickers without a cache are left as they are."""
    def work(sym, ctx):
        raw = load_raw(sym)
        return score_raw(raw) if raw else None
    return _run(universe_name, "rescore", work, symbols)
