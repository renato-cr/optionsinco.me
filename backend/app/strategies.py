"""Candidate trade generation + 0–100 scoring for the five income strategies.
Rules and weights come from config.py; see docs/strategy-rules.md for the reasoning."""
import math
from datetime import date

from . import config, pricing
from .technicals import lin, technical_fit

YEAR = 365.0


# ----------------------------------------------------------------------------- option rows
def build_rows(df, side, S, T, r, q):
    """Normalise one side of a chain. Our own IV is solved from the mid; delta follows from it.
    When the market is closed Yahoo often zeroes bid/ask for the whole chain -> fall back to last price."""
    kind = "call" if side == "calls" else "put"
    stale = bool((df["bid"].fillna(0) > 0).sum() == 0)
    rows = []
    for rec in df.to_dict("records"):
        K = float(rec["strike"])
        bid, ask = float(rec.get("bid") or 0), float(rec.get("ask") or 0)
        last = float(rec.get("lastPrice") or 0)
        if stale:
            bid = ask = last
        mid = (bid + ask) / 2 if bid > 0 and ask > 0 else (bid or last)
        iv = pricing.implied_vol(mid, S, K, T, r, q, kind)
        if iv is None:
            y = rec.get("impliedVolatility")
            iv = float(y) if y and 0.03 < y < 3 else None
        if iv is None:
            continue
        d = pricing.delta(S, K, T, r, q, iv, kind)
        oi = int(rec.get("openInterest") or 0) if not (isinstance(rec.get("openInterest"), float) and math.isnan(rec["openInterest"])) else 0
        vol = rec.get("volume")
        vol = 0 if vol is None or (isinstance(vol, float) and math.isnan(vol)) else int(vol)
        rows.append({
            "type": kind, "strike": K, "bid": bid, "ask": ask, "mid": mid, "last": last,
            "iv": iv, "delta": d, "abs_delta": abs(d), "oi": oi, "volume": vol,
            "rel_spread": (ask - bid) / mid if mid > 0 else 1.0, "stale": stale,
        })
    rows.sort(key=lambda x: x["strike"])
    return rows, stale


def _spread_ok(row, max_rel):
    """Bid-ask is acceptable if tight relative to mid, or tight in dollars (cheap options)."""
    if row["bid"] <= 0 or row["ask"] <= 0:
        return False  # one-sided ("dust") quote: no real market, however tight it looks in dollars
    return row["rel_spread"] <= max_rel or (row["ask"] - row["bid"]) <= config.ABS_SPREAD_OK


def tradable(row, stale):
    """Gate for options we sell (single options and short legs)."""
    if row["bid"] <= 0 or row["oi"] < config.MIN_OPEN_INTEREST:
        return False
    return stale or _spread_ok(row, config.MAX_REL_SPREAD)


def long_leg_ok(row, stale):
    """Looser gate for the protective leg we buy."""
    if row["ask"] <= 0 or (not stale and (row["bid"] <= 0 or row["oi"] < config.LONG_LEG_MIN_OI)):
        return False
    return stale or _spread_ok(row, config.LONG_LEG_MAX_REL_SPREAD)


# ----------------------------------------------------------------------------- scoring pieces
def band(b, digits=2):
    return f"{b[0]:.{digits}f}–{b[1]:.{digits}f}"


def delta_fit(d, band, tol):
    lo, hi = band
    if lo <= d <= hi:
        return 1.0
    dist = lo - d if d < lo else d - hi
    return max(0.0, 1 - dist / tol)


def dte_fit(dte, band):
    lo, hi = band
    if lo <= dte <= hi:
        return 1.0
    if dte > hi:
        return max(0.0, 1 - (dte - hi) / 25)
    return max(0.0, 1 - (lo - dte) / 15)


def oi_fit(oi):
    return lin(math.log10(max(oi, 1)), math.log10(50), math.log10(1000))


def single_liquidity(row):
    if row["stale"]:
        return oi_fit(row["oi"])
    spread_q = max(lin(row["rel_spread"], 0.25, 0.05), lin(row["ask"] - row["bid"], config.ABS_SPREAD_OK, 0.03))
    return 0.6 * spread_q + 0.4 * oi_fit(row["oi"])


def multi_liquidity(legs, full_at, zero_at):
    oi = oi_fit(min(l["oi"] for l in legs))
    if any(l["stale"] for l in legs):
        return oi
    ba = sum(l["ask"] - l["bid"] for l in legs)
    return 0.5 * lin(ba, zero_at, full_at) + 0.5 * oi


def quality_fit(meta, strategy):
    def part(v, ok):
        return 0.125 if v is None else (0.25 if ok(v) else 0.0)
    s = (part(meta.get("profit_margin"), lambda v: v > 0) + part(meta.get("roe"), lambda v: v > 0.10)
         + part(meta.get("revenue_growth"), lambda v: v > 0) + part(meta.get("recommendation_mean"), lambda v: v <= 2.5))
    avoid = strategy == "cc" and any(k in (meta.get("industry") or "") for k in config.CC_AVOID_INDUSTRY_KEYWORDS)
    return (s * 0.5 if avoid else s), avoid


def color_for(score):
    if score >= config.GREEN_MIN:
        return "green"
    if score >= config.YELLOW_MIN:
        return "yellow"
    return "red"


LABELS = {"delta": "Delta fit", "dte": "DTE fit", "premium": "Premium vs target", "iv": "IV environment",
          "technical": "Chart setup", "liquidity": "Liquidity", "quality": "Stock quality"}


def finalize(card, rule, fits, details, ctx, strategy):
    """Weighted sum of component fits, then event adjustments (earnings, dividends)."""
    w = rule["weights"]
    comps = [{"key": k, "label": LABELS[k], "points": round(fits[k] * w[k], 1), "max": w[k], "detail": details.get(k, "")}
             for k in w]
    score = sum(c["points"] for c in comps)
    raw_score = score  # before caps/penalties; used to break ties between capped cards
    adjustments, flags = [], list(card.get("flags", []))

    def cap(limit, label):
        nonlocal score
        if score > limit:
            adjustments.append({"label": f"{label} — capped at {limit}", "points": round(limit - score, 1)})
            score = limit

    # Hard conditions: tradable market, chart suits the strategy, and spreads/condors need elevated IV.
    if "pop_floor" in rule:
        floor, limit = rule["pop_floor"]
        pop = card["metrics"].get("pop")
        if pop is not None and pop < floor:
            cap(limit, f"Probability of profit {pop:.0%} vs minimum {floor:.0%}")
    if fits["liquidity"] < config.LIQUIDITY_GREEN_MIN:
        cap(config.LIQUIDITY_CAP, f"Liquidity score {fits['liquidity']:.0%} vs minimum {config.LIQUIDITY_GREEN_MIN:.0%} for a green rating")
    tech = fits["technical"]
    for threshold, limit in rule.get("chart_caps", []):
        if tech < threshold:
            cap(limit, f"Chart setup {tech:.0%} vs minimum {threshold:.0%} for this strategy")
            break
    if "iv_cap" in rule:
        min_iv, limit = rule["iv_cap"]
        if ctx["iv_value"] is not None and ctx["iv_value"] < min_iv:
            cap(limit, f"IV Score {ctx['iv_value']} vs minimum {min_iv} (premium sellers want elevated IV)")

    exp = date.fromisoformat(card["expiration"])
    e = ctx["earnings_date"]
    if e and ctx["today"] <= e <= exp:
        if "earnings_cap" in rule:
            if score > rule["earnings_cap"]:
                adjustments.append({"label": f"Earnings {e:%b %-d} before expiration — capped at {rule['earnings_cap']}",
                                    "points": round(rule["earnings_cap"] - score, 1)})
                score = rule["earnings_cap"]
        else:
            adjustments.append({"label": f"Earnings {e:%b %-d} before expiration", "points": -rule["earnings_penalty"]})
            score -= rule["earnings_penalty"]
        flags.append({"level": "red", "text": f"Earnings {e:%b %-d} falls before expiration"})
    elif e and 0 < (e - exp).days <= 7:
        adjustments.append({"label": f"Earnings {e:%b %-d}, within a week after expiration", "points": -5})
        score -= 5
        flags.append({"level": "yellow", "text": f"Earnings {e:%b %-d}, shortly after expiration"})
    elif not e:
        flags.append({"level": "yellow", "text": "Next earnings date not confirmed"})

    if strategy == "cc":
        xd = ctx["ex_dividend_date"]
        if xd and ctx["today"] <= xd < exp:
            div = ctx["dividend_per_share"]
            leg = card["legs"][0]
            extrinsic = leg["mid"] - max(0.0, ctx["spot"] - leg["strike"])
            if div and extrinsic < div:
                adjustments.append({"label": f"Ex-dividend {xd:%b %-d}: extrinsic ${extrinsic:.2f} < dividend ${div:.2f} (early assignment risk)",
                                    "points": -10})
                score -= 10
                flags.append({"level": "red", "text": f"Early-assignment risk around ex-dividend {xd:%b %-d}"})
            else:
                flags.append({"level": "info", "text": f"Ex-dividend {xd:%b %-d} before expiration — you still collect it if not assigned early"})
    if strategy == "csp":
        xd = ctx["ex_dividend_date"]
        if xd and ctx["today"] <= xd < exp:
            flags.append({"level": "info", "text": f"Ex-dividend {xd:%b %-d} before expiration (puts already price this in)"})

    if ctx["price_days"] < config.MIN_CHART_DAYS:
        flags.append({"level": "yellow", "text": f"Recently listed: only {ctx['price_days']} days of price history, so the chart and IV scores are rough"})
    if card["dte"] < config.SHORT_DTE_WARN:
        flags.append({"level": "yellow", "text": f"Short-dated ({card['dte']} DTE): price moves hit harder near expiration"})
    if any(l.get("stale") for l in card["legs"]):
        flags.append({"level": "yellow", "text": "Market closed — prices are last trades, not live bid/ask"})

    score = max(0, min(100, round(score)))
    card.update({"score": score, "raw_score": round(raw_score, 1), "color": color_for(score), "components": comps, "adjustments": adjustments, "flags": flags})
    return card


def leg_out(row, action):
    return {"action": action, "type": row["type"], "strike": row["strike"], "bid": round(row["bid"], 2),
            "ask": round(row["ask"], 2), "mid": round(row["mid"], 2), "iv": round(row["iv"], 4),
            "delta": round(row["delta"], 3), "oi": row["oi"], "volume": row["volume"], "stale": row["stale"]}


# ----------------------------------------------------------------------------- strategies
def covered_calls(exp, dte, calls, stale, ctx):
    rule = config.STRATEGIES["cc"]
    S, T, r, q = ctx["spot"], dte / YEAR, ctx["r"], ctx["q"]
    out = []
    for c in calls:
        if not (rule["delta_scan"][0] <= c["abs_delta"] <= rule["delta_scan"][1]) or not tradable(c, stale):
            continue
        K, prem = c["strike"], c["bid"]
        y = prem / S
        monthly = y * 30 / dte
        em = pricing.expected_move(S, c["iv"], T)
        m = {
            "premium": prem, "premium_contract": prem * 100, "mid": c["mid"],
            "yield": y, "annualized_yield": y * YEAR / dte, "monthly_yield": monthly,
            "if_called_return": (K - S + prem) / S, "if_called_annualized": (K - S + prem) / S * YEAR / dte,
            "breakeven": S - prem, "pop": pricing.prob_above(S, S - prem, T, r, q, c["iv"]),
            "prob_otm": 1 - pricing.prob_above(S, K, T, r, q, c["iv"]),
            "distance_pct": K / S - 1, "distance_sigma": (K - S) / em if em else None, "expected_move": em,
            "capital": S * 100, "max_profit": (K - S + prem) * 100, "extrinsic": c["mid"] - max(0, S - K),
        }
        fits = {
            "delta": delta_fit(c["abs_delta"], rule["delta_band"], rule["delta_tol"]),
            "dte": dte_fit(dte, rule["dte_band"]),
            "premium": lin(monthly, rule["monthly_yield_target"] * rule.get("premium_zero_frac", 0.5), rule["monthly_yield_target"]),
        }
        details = {
            "delta": f"Delta {c['abs_delta']:.2f} vs target {band(rule['delta_band'])}",
            "dte": f"{dte} DTE vs target {band(rule['dte_band'], 0)}",
            "premium": f"{monthly:.2%} per 30 days vs target {rule['monthly_yield_target']:.1%}",
            "liquidity": f"Bid-ask ${c['ask'] - c['bid']:.2f} ({c['rel_spread']:.0%} of mid) vs target ≤ 5% (max {config.MAX_REL_SPREAD:.0%}), open interest {c['oi']:,}",
        }
        out.append(_card("cc", exp, dte, [leg_out(c, "sell")], m, fits, details, single_liquidity(c), ctx, rule,
                         f"Sell ${K:g} call · 1 per 100 shares"))
    return out


def cash_secured_puts(exp, dte, puts, stale, ctx):
    rule = config.STRATEGIES["csp"]
    S, T, r, q = ctx["spot"], dte / YEAR, ctx["r"], ctx["q"]
    out = []
    for p in puts:
        if not (rule["delta_scan"][0] <= p["abs_delta"] <= rule["delta_scan"][1]) or not tradable(p, stale):
            continue
        K, prem = p["strike"], p["bid"]
        y = prem / (K - prem)
        monthly = prem / K * 30 / dte
        em = pricing.expected_move(S, p["iv"], T)
        m = {
            "premium": prem, "premium_contract": prem * 100, "mid": p["mid"],
            "yield": y, "annualized_yield": y * YEAR / dte, "monthly_yield": monthly,
            "breakeven": K - prem, "effective_buy_price": K - prem, "discount_pct": (K - prem) / S - 1,
            "pop": pricing.prob_above(S, K - prem, T, r, q, p["iv"]),
            "prob_otm": pricing.prob_above(S, K, T, r, q, p["iv"]),
            "distance_pct": K / S - 1, "distance_sigma": (K - S) / em if em else None, "expected_move": em,
            "capital": K * 100, "max_loss": (K - prem) * 100,
        }
        fits = {
            "delta": delta_fit(p["abs_delta"], rule["delta_band"], rule["delta_tol"]),
            "dte": dte_fit(dte, rule["dte_band"]),
            "premium": lin(monthly, rule["monthly_yield_target"] * rule.get("premium_zero_frac", 0.5), rule["monthly_yield_target"]),
        }
        details = {
            "delta": f"Delta {p['abs_delta']:.2f} vs target {band(rule['delta_band'])}",
            "dte": f"{dte} DTE vs target {band(rule['dte_band'], 0)}",
            "premium": f"{monthly:.2%} of strike per 30 days vs target {rule['monthly_yield_target']:.1%}",
            "liquidity": f"Bid-ask ${p['ask'] - p['bid']:.2f} ({p['rel_spread']:.0%} of mid) vs target ≤ 5% (max {config.MAX_REL_SPREAD:.0%}), open interest {p['oi']:,}",
        }
        out.append(_card("csp", exp, dte, [leg_out(p, "sell")], m, fits, details, single_liquidity(p), ctx, rule,
                         f"Sell ${K:g} put · cash-secured"))
    return out


def _vertical_sides(rows, stale, scan, kind):
    """(short, long) pairs: long leg 1–2 strikes further OTM."""
    pairs = []
    for i, s in enumerate(rows):
        if not (scan[0] <= s["abs_delta"] <= scan[1]) or not tradable(s, stale):
            continue
        for step in (1, 2):
            j = i - step if kind == "put" else i + step
            if 0 <= j < len(rows):
                l = rows[j]
                if long_leg_ok(l, stale):
                    # Realistic fill: halfway between mid and natural (short bid − long ask).
                    credit = ((s["mid"] - l["mid"]) + (s["bid"] - l["ask"])) / 2
                    width = abs(s["strike"] - l["strike"])
                    if 0.05 <= credit < width:
                        pairs.append((s, l, credit, width, step))
    return pairs


def credit_spreads(strategy, exp, dte, rows, stale, ctx):
    rule = config.STRATEGIES[strategy]
    kind = "put" if strategy == "bps" else "call"
    S, T, r, q = ctx["spot"], dte / YEAR, ctx["r"], ctx["q"]
    out = []
    for s, l, credit, width, step in _vertical_sides(rows, stale, rule["delta_scan"], kind):
        ba = (s["ask"] - s["bid"]) + (l["ask"] - l["bid"])
        if not stale and ba > config.MAX_COMBO_SPREAD_2:
            continue  # combined market too wide to fill near the quoted credit
        nat = s["bid"] - l["ask"]
        max_loss = width - credit
        if kind == "put":
            be = s["strike"] - credit
            pop = pricing.prob_above(S, be, T, r, q, s["iv"])
        else:
            be = s["strike"] + credit
            pop = 1 - pricing.prob_above(S, be, T, r, q, s["iv"])
        ror = credit / max_loss
        cw = credit / width
        em = pricing.expected_move(S, s["iv"], T)
        m = {
            "credit": credit, "credit_natural": nat, "credit_mid": s["mid"] - l["mid"],
            "credit_contract": credit * 100, "width": width,
            "credit_to_width": cw, "max_profit": credit * 100, "max_loss": max_loss * 100,
            "yield": ror, "annualized_yield": ror * YEAR / dte, "breakeven": be, "pop": pop,
            "prob_otm": 1 - s["abs_delta"], "distance_pct": s["strike"] / S - 1,
            "distance_sigma": (s["strike"] - S) / em if em else None, "expected_move": em,
            "capital": max_loss * 100, "adjust_delta": 0.35,
        }
        fits = {
            "delta": delta_fit(s["abs_delta"], rule["delta_band"], rule["delta_tol"]),
            "dte": dte_fit(dte, rule["dte_band"]),
            "premium": lin(cw, *rule["credit_width"]),
        }
        details = {
            "delta": f"Short delta {s['abs_delta']:.2f} vs target {band(rule['delta_band'])}",
            "dte": f"{dte} DTE vs target {band(rule['dte_band'], 0)}",
            "premium": f"Credit {cw:.0%} of ${width:g} width vs target {rule['credit_width'][1]:.0%} (return on risk {ror:.0%})",
            "liquidity": f"Combined bid-ask ${ba:.2f} vs target ≤ $0.40 (max ${config.MAX_COMBO_SPREAD_2:.2f}), min open interest {min(s['oi'], l['oi']):,}",
        }
        verb = "put" if kind == "put" else "call"
        desc = f"Sell ${s['strike']:g} {verb} / buy ${l['strike']:g} {verb}"
        out.append(_card(strategy, exp, dte, [leg_out(s, "sell"), leg_out(l, "buy")], m, fits, details,
                         multi_liquidity([s, l], 0.40, 1.00), ctx, rule, desc))
    return out


def iron_condors(exp, dte, calls, puts, stale, ctx):
    rule = config.STRATEGIES["ic"]
    S, T, r, q = ctx["spot"], dte / YEAR, ctx["r"], ctx["q"]

    def rank(pairs, band):
        return sorted(pairs, key=lambda p: (-delta_fit(p[0]["abs_delta"], band, rule["delta_tol"]), -p[2] / p[3]))[:6]

    put_sides = rank(_vertical_sides(puts, stale, rule["put_scan"], "put"), rule["put_delta_band"])
    call_sides = rank(_vertical_sides(calls, stale, rule["call_scan"], "call"), rule["call_delta_band"])
    out = []
    for ps, pl, pc, pw, pstep in put_sides:
        for cs, cl, cc, cw_, cstep in call_sides:
            if pstep != cstep or cs["strike"] <= ps["strike"]:
                continue
            credit = pc + cc
            width = max(pw, cw_)
            if credit >= width:
                continue
            if not stale and sum(x["ask"] - x["bid"] for x in (ps, pl, cs, cl)) > config.MAX_COMBO_SPREAD_4:
                continue  # four-leg market too wide
            max_loss = width - credit
            be_lo, be_hi = ps["strike"] - credit, cs["strike"] + credit
            pop = max(0.0, pricing.prob_above(S, be_lo, T, r, q, ps["iv"]) - pricing.prob_above(S, be_hi, T, r, q, cs["iv"]))
            ror = credit / max_loss
            ratio = credit / width
            em = pricing.expected_move(S, (ps["iv"] + cs["iv"]) / 2, T)
            m = {
                "credit": credit, "credit_contract": credit * 100,
                "credit_natural": (ps["bid"] - pl["ask"]) + (cs["bid"] - cl["ask"]),
                "credit_mid": (ps["mid"] - pl["mid"]) + (cs["mid"] - cl["mid"]), "width": width,
                "credit_to_width": ratio, "max_profit": credit * 100, "max_loss": max_loss * 100,
                "yield": ror, "annualized_yield": ror * YEAR / dte,
                "breakeven_low": be_lo, "breakeven_high": be_hi, "pop": pop,
                "range_pct": (be_lo / S - 1, be_hi / S - 1), "expected_move": em,
                "expected_low": S - em, "expected_high": S + em,
                "capital": max_loss * 100, "profit_target": credit * 0.8 * 100,
                "adjust_delta_put": ps["abs_delta"] + 0.15, "adjust_delta_call": cs["abs_delta"] + 0.15,
            }
            fits = {
                "delta": 0.5 * delta_fit(ps["abs_delta"], rule["put_delta_band"], rule["delta_tol"])
                         + 0.5 * delta_fit(cs["abs_delta"], rule["call_delta_band"], rule["delta_tol"]),
                "dte": dte_fit(dte, rule["dte_band"]),
                "premium": lin(ratio, *rule["credit_width"]),
            }
            legs = [ps, pl, cs, cl]
            ba = sum(l["ask"] - l["bid"] for l in legs)
            details = {
                "delta": (f"Short put delta {ps['abs_delta']:.2f} vs target {band(rule['put_delta_band'])}; "
                          f"short call delta {cs['abs_delta']:.2f} vs target {band(rule['call_delta_band'])}"),
                "dte": f"{dte} DTE vs target {band(rule['dte_band'], 0)}",
                "premium": f"Credit {ratio:.0%} of ${width:g} width vs target {rule['credit_width'][1]:.0%} (return on risk {ror:.0%})",
                "liquidity": f"Combined bid-ask ${ba:.2f} across 4 legs vs target ≤ $0.60 (max ${config.MAX_COMBO_SPREAD_4:.2f}), min open interest {min(l['oi'] for l in legs):,}",
            }
            desc = f"${pl['strike']:g}/{ps['strike']:g} puts + ${cs['strike']:g}/{cl['strike']:g} calls"
            out.append(_card("ic", exp, dte, [leg_out(ps, "sell"), leg_out(pl, "buy"), leg_out(cs, "sell"), leg_out(cl, "buy")],
                             m, fits, details, multi_liquidity(legs, 0.60, 1.40), ctx, rule, desc))
    return out


MANAGEMENT = {
    "cc": "Let it expire if the stock stays below the strike. If it is in the money ~5 days before expiry, or the short call's delta passes 0.80, "
          "roll out to a new 30–45 DTE call at 0.25–0.35 delta. Watch ex-dividend dates for early assignment.",
    "csp": "If the stock stays above the strike you keep the premium and can repeat. If assigned, you own 100 shares at the "
           "effective price and can start selling covered calls at or above it. To avoid assignment, roll down and out.",
    "bps": "Monitor daily. If the short put's delta rises above 0.35–0.40, close the whole spread; don't roll it. "
           "If the screener still likes the stock afterwards, open a fresh trade. Otherwise hold to expiration (no early profit target).",
    "bcs": "Monitor daily. If the short call's delta rises above 0.35–0.40, close the whole spread; don't roll it. "
           "If the screener still likes the stock afterwards, open a fresh trade. Otherwise hold to expiration (no early profit target).",
    "ic": "Take profits once about 80% of the credit is captured (typically around 14–20 DTE). If either short leg's delta rises "
          "by 0.15 from entry, close the whole condor; don't roll it. Re-enter fresh if the screener still likes the stock.",
}


def _card(strategy, exp, dte, legs, metrics, fits, details, liquidity, ctx, rule, description):
    fits["iv"] = ctx["iv_fit"]
    fits["technical"] = ctx["tech_fit"][strategy][0]
    fits["liquidity"] = liquidity
    q, avoid = ctx["quality"][strategy]
    fits["quality"] = q
    details["iv"] = ctx["iv_detail"]
    details["technical"] = ctx["tech_fit"][strategy][1]
    details["quality"] = "Biotech/pharma: halved for covered calls (binary news risk)" if avoid else "Profit margin, ROE, revenue growth, analyst rating"
    flags = [{"level": "yellow", "text": "Biotech/pharma: covered calls carry binary news risk"}] if avoid else []
    card = {
        "id": f"{strategy}-{exp}-" + "-".join(f"{l['strike']:g}" for l in legs),
        "strategy": strategy, "expiration": exp, "dte": dte, "description": description,
        "legs": legs, "metrics": {k: (round(v, 4) if isinstance(v, float) else v) for k, v in metrics.items()},
        "management": MANAGEMENT[strategy], "flags": flags,
    }
    return finalize(card, rule, fits, details, ctx, strategy)


def evaluate(raw, rf, tech, ivs, iv_fit, iv_detail):
    """All cards for all strategies for one ticker."""
    S = raw["spot"]
    meta = raw["meta"]
    dy = meta.get("dividend_yield") or 0
    q = dy / 100 if dy > 0.2 else dy  # yfinance reports percent in recent versions
    today = config.today_et()

    def d(v):
        return date.fromisoformat(v) if v else None

    e = d(meta.get("earnings_date"))
    ctx = {
        "spot": S, "r": rf, "q": q, "today": today,
        "earnings_date": e if e and e >= today else None,
        "ex_dividend_date": d(meta.get("ex_dividend_date")),
        "dividend_per_share": meta.get("dividend_per_share"),
        "iv_fit": iv_fit, "iv_detail": iv_detail, "iv_value": ivs.get("value"),
        "price_days": tech["days"],
        "tech_fit": {s: technical_fit(s, S, tech) for s in config.STRATEGY_ORDER},
        "quality": {s: quality_fit(meta, s) for s in config.STRATEGY_ORDER},
    }

    cards = {s: [] for s in config.STRATEGY_ORDER}
    for exp, ch in raw["chains"].items():
        dte, T = ch["dte"], ch["dte"] / YEAR
        calls, cstale = build_rows(ch["calls"], "calls", S, T, rf, q)
        puts, pstale = build_rows(ch["puts"], "puts", S, T, rf, q)
        stale = cstale or pstale
        per = {
            "cc": covered_calls(exp, dte, calls, stale, ctx),
            "csp": cash_secured_puts(exp, dte, puts, stale, ctx),
            "bps": credit_spreads("bps", exp, dte, puts, stale, ctx),
            "bcs": credit_spreads("bcs", exp, dte, calls, stale, ctx),
            "ic": iron_condors(exp, dte, calls, puts, stale, ctx),
        }
        for s, lst in per.items():
            lst.sort(key=lambda c: (-c["score"], -c["raw_score"]))
            cards[s].extend(lst[: config.CARDS_PER_EXPIRATION])
    for s in cards:
        cards[s].sort(key=lambda c: (c["expiration"], -c["score"], -c["raw_score"]))
    return cards, ctx
