# OptionsInco.me — Strategy Rules & Scoring

This file is the **spec the scoring engine implements**. It combines widely used option-income guidelines
with standard options math and the limits of the free data source. Every threshold here is a value in
[`backend/app/config.py`](../backend/app/config.py); when the two differ, `config.py` is what runs.

---

## 1. Principles

- Be a **net option seller**, like an insurance company: collect premium, let time decay work,
  win often (target 75–90% win rate), and keep losses small by closing early.
- Expected value example: a seller who wins ~85% of the time with 2R risk for 1R reward earns about
  0.55R per trade, versus ~0.385R for a typical option buyer.
- Sell when premiums are rich: an **IV Percentile of 30–50 or more** is a recurring entry condition.
- Stocks carry **earnings, dividend and gap risk** that indexes don't. Earnings dates and ex-dividend
  dates are therefore first-class inputs.
- Only use **fundamentally strong** companies you'd be happy to own (large, established names are a good start).
  Avoid biotech and pharma for covered calls (binary events such as trial results and approvals).
- Position sizing: **20% × max loss < 2% of account value**.

## 2. Strategy rules

| | Covered Call | Cash-Secured Put | Bull Put Spread | Bear Call Spread | Iron Condor |
|---|---|---|---|---|---|
| Outlook | Long-term bullish, short-term flat or pulling back | Want to own at a discount | Neutral to bullish | Neutral to bearish | Neutral, range-bound |
| Ideal chart | Overextended, below resistance | Pulled back near support (within 5–10% of the price you'd pay) | Uptrend, at support or breaking out | Downtrend, at resistance or breaking down | Mid-range between support and resistance |
| Short-strike delta | **0.25–0.35** (see §7) | **0.20–0.30** | **0.20–0.25** | **0.20–0.25** | Call **0.10–0.15**, put **0.13–0.18** |
| DTE | **30–45** | **30–45** | **45–60** | **45–60** | **45–60** |
| Premium target | **1.5% of stock per 30 days** (see §7) | **≥ 2% of strike** per 30 days | Credit vs. width (see §4) | Credit vs. width | Credit vs. width |
| IV Percentile | > 40 ideal | > 40 | ≥ 40–50 | ≥ 40–50 | > 30–50 |
| Earnings before expiry | Penalized | Penalized | **Avoid** | **Avoid** | **Avoid** |
| Wing / long strike | — | — | 1–2 strikes below the short | 1–2 strikes above the short | 1–2 strikes beyond each short |
| Liquidity | Tight bid-ask, OI | Tight bid-ask, OI | Combined bid-ask ≤ $1.00 | Combined bid-ask ≤ $1.00 | Combined bid-ask ≤ $1.50 |
| Manage / exit | Let expire below the strike. If ITM ~5 days out or delta > 0.80, roll out to a new 30–45 DTE call | Roll down and out if you don't want assignment | Close when the short delta passes 0.35–0.40 | Same | Close when a short delta rises by 0.15; take profit at 80% of the credit at 14–20 DTE |

The wheel: sell a CSP → if assigned, sell covered calls at or above cost basis → if called away, sell a CSP again.

## 3. Data available from the free source (yfinance, verified 2026-11-25)

- **Have:** option chains (strike, bid, ask, last, volume, open interest, implied volatility),
  expiration list, spot price, 1-year daily history, next earnings date, ex-dividend date and yield,
  sector and industry, basic fundamentals.
- **Missing, so we compute:** delta and probabilities (Black-Scholes from each contract's IV),
  expected move, breakevens, yields.
- **Missing, so we approximate:** *IV Percentile* (Yahoo has no IV history).
  1. Every update stores the day's 30-day ATM IV per ticker (`state/iv_history.csv`). After 60 days of
     history the site switches to a true IV percentile.
  2. Until then it uses an **IV estimate**: current ATM IV against the stock's 1-year range of 20-day
     realized volatility (percentile), blended with the IV/HV ratio. Marked "est." / "*" on the site.
- **Expiration coverage:** Yahoo lists weeklies near-term and then mostly monthlies, so the 45–60 DTE
  window often holds only one expiration. We scan **14–75 DTE** and let the DTE-fit score prefer the ideal range.
- **Update schedule:** NYSE trading days only (holidays skipped, early closes respected), at the open + 5 minutes
  and then every 2 hours while the market is open: 9:35, 11:35, 13:35, 15:35 New York time
  (9:35 and 11:35 on 1 pm early-close days). Metadata (earnings, dividends, fundamentals) refreshes about daily.

## 4. Derived metrics shown on each trade card

| Metric | Definition |
|---|---|
| Strike(s), expiration, DTE | — |
| Bid / mid / ask (per share and per contract ×100) | Yields use the **bid** (conservative); mid shown for limit orders |
| Delta | Black-Scholes from the contract IV, r ≈ 3-month T-bill |
| Probability OTM at expiry | ≈ N(d2): for CC this is "keep shares", for CSP "not assigned" |
| **Probability of profit (POP)** | P(price at expiry beyond breakeven), lognormal using IV. IC = P(between both breakevens) |
| Breakeven(s) | CC: stock − premium · CSP: strike − premium · Bull put: short − credit · Bear call: short + credit · IC: both |
| Distance to strike | % OTM from spot, and in expected-move σ units |
| Expected move to expiry | spot × IV × √(DTE/365) |
| Max profit / max loss | Spreads and IC: credit / (width − credit) × 100 |
| **Yield** | CC: premium ÷ spot · CSP: premium ÷ (strike − premium) · Spreads/IC: credit ÷ max loss (return on risk) |
| **Annualized yield** | yield × 365 / DTE |
| Monthly-normalized yield | yield × 30 / DTE (compared against the monthly premium target) |
| Credit / width | Spreads and IC; higher is a better reward for the risk taken |
| Liquidity | Bid-ask in $ and % of mid, open interest, volume |
| Event flags | Earnings before expiry, ex-dividend before expiry (CC early-assignment risk) |
| Capital required | CC: 100 × spot · CSP: 100 × strike · Spreads/IC: max loss (buying power) |
| Management plan | Strategy-specific: delta trigger to close, profit-take target |

## 5. Scoring model (0–100 per trade card)

Each component scores 0–1 and is then weighted. **Hard gates** cap the score regardless of other factors.

| Component | CC | CSP | Bull Put | Bear Call | IC |
|---|---|---|---|---|---|
| Delta fit (1 inside the target band, decays outside) | 20 | 15 | 15 | 15 | 15 |
| DTE fit | 10 | 10 | 10 | 10 | 10 |
| Premium vs. target (monthly yield / credit-to-width) | 20 | 25 | 20 | 20 | 20 |
| IV environment (IV Score) | 15 | 15 | 15 | 15 | 15 |
| Trend / chart fit | 15 | 15 | 20 | 20 | 20 |
| Liquidity (spread, OI, volume) | 10 | 10 | 15 | 15 | 15 |
| Quality / suitability (fundamentals, sector) | 10 | 10 | 5 | 5 | 5 |

IV Score earns nothing at 15 and full points at 45. Spreads score at most 65 when the IV Score is below 30
(iron condors: below 35).

**Event adjustments**
- Earnings before expiration:
  - Spreads and IC: **hard cap at 35 (red)**, because these trades should avoid earnings.
  - CC and CSP: **−25 points**, flagged on the card.
- Ex-dividend before expiration (CC only): −10 if the call's extrinsic value is below the dividend (early-assignment risk).
- Earnings within 7 days *after* expiry: −5 (IV-crush timing / pin-risk awareness), informational.

**Probability floor:** spreads and iron condors with a probability of profit below 70% are capped at 54 (red).

**Liquidity gates** (a contract that fails is discarded, not shown):
- Short legs and single options: bid and ask both > 0, open interest ≥ 100, bid-ask ≤ 25% of mid
  (or ≤ $0.10 in dollars for cheap options).
- Long legs: open interest ≥ 10, bid-ask ≤ 50% of mid.
- Combined bid-ask: ≤ $1.00 for 2-leg spreads, ≤ $1.50 for iron condors.
- A liquidity score below 0.40 caps the card at 69 (yellow).

**Chart-fit signals** (from daily history): price vs. SMA 20/50/200, RSI(14), distance from the
20-day high/low (resistance/support proxy), 50-day slope and range width (sideways detection).
- CC: higher score when RSI is elevated or price is extended above SMA20, still above SMA200 long-term.
- CSP: price pulled back toward support / SMA50, long-term trend (SMA200) intact.
- Bull put: uptrend (price > SMA50 > SMA200), not overbought.
- Bear call: downtrend (price < SMA50 < SMA200), not oversold.
- IC: flat SMA50 slope, price mid-range, low trend strength.
- A poor chart fit caps the score (CC/CSP: 60 below a 0.30 fit, 69 below 0.45; spreads/IC: 50 below 0.40, 69 below 0.60).

- **New listings** (under 200 days of price history): averages and trend mean little, so chart fit is held at 0.50 or
  below, the trend shows as "new", and each card carries a warning.

**Card colours:** ≥ 70 green · 55–69 yellow · < 55 red. Up to 5 cards per expiration.

## 6. Stock-level light (main grid)

For each ticker × strategy, generate all candidate trades (per expiration, the best-fit strikes plus nearby
strikes), score them, then:
- **Green**: best card ≥ 70
- **Yellow**: best card 55–69
- **Red**: best card < 55, or no tradable candidates

Grid sort order within a strategy column: green → yellow → red, ties broken by best score.

## 7. Calibration notes

**Cash-secured puts:** a 2%-of-strike target in 30–45 days at 20–30Δ needs fairly high IV.
Live check 2026-11-25: KO $95 put, 29 DTE, ~27Δ, bid $1.14 = **1.2%** of strike.
Low-volatility large caps rarely reach 2%, so the premium component uses a **sliding scale**
(full credit at target, partial credit from ~50% of target) instead of pass/fail. Otherwise most of the
grid would be red.

**Covered calls:** the common 0.40–0.45 delta guideline is close to the money, so shares get called away
roughly 40–45% of the time. The screener targets **0.25–0.35** (keeps shares more often) with a
**1.5%/month** premium target to match.

**Findings from a 2-year backtest of an earlier version of this screener (2026-11-26):**
- One-sided quotes are rejected on every leg (bid and ask must both be > 0). This prevents false greens from a stale wing ask.
- Spreads and iron condors with probability of profit below 70% are capped at 54 (red).
- Exit advice: close on a delta breach and don't roll (rolling was the worst variant; close-on-breach the best).
  No 50% profit target and no blanket close at 21 DTE. The condor's 80% take-profit stays.
- "Today" is the New York market date, not the server's local date.
- Expirations from 14 DTE are scanned (short-dated cards get a warning and low DTE points).
- Iron condor minimum IV Score is 35.
- Higher scores among greens didn't win more often in the backtest, so greens are best sized equally.

## 8. Not covered yet

Rolling/adjustment calculators, position tracking, a wheel tracker (cost basis per position),
FOMC calendar for index ETFs, earnings-probability spreads, diagonals and calendars.

*Educational screening tool. Not investment advice.*
