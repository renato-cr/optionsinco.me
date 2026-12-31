"""All tunable thresholds live here. See docs/strategy-rules.md for the reasoning behind each value."""
import os
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[2]
DATA_DIR = ROOT / "data"
DB_PATH = Path(os.environ.get("OI_DB_PATH") or DATA_DIR / "options_income.db")  # working DB; the build hydrates it from state/
FRONTEND_DIR = ROOT / "frontend"
SITE_DATA_DIR = FRONTEND_DIR / "data"   # published JSON the static site reads
STATE_DIR = ROOT / "state"              # committed: IV history + metadata cache (survives between CI runs)

# --- Data fetch -------------------------------------------------------------
SCAN_DTE_MIN = 14          # scan a wider window than the ideal; DTE fit does the preferring
SHORT_DTE_WARN = 21        # cards under this DTE get a short-dated warning
SCAN_DTE_MAX = 75
REQUEST_DELAY_SEC = 0.35   # polite throttle between Yahoo requests
METADATA_MAX_AGE_HOURS = 20  # earnings / dividends / fundamentals refreshed ~daily
DEFAULT_RISK_FREE = 0.04

# --- Schedule (NYSE sessions, America/New_York) -----------------------------
# Updates run on NYSE trading days only (holidays skipped, early closes respected, DST handled by the calendar):
# first at the open (+ a few minutes so quotes populate), then every 2 hours while the market is open.
SCHEDULE_TZ = "America/New_York"
OPEN_DELAY_MIN = 5          # 9:30 open -> 9:35 first update
SLOT_EVERY_MIN = 120        # then 11:35, 13:35, 15:35 on a regular day (9:35, 11:35 on a 1pm early close)
LATE_GRACE_MIN = 90         # a late-starting CI run may still fill the last slot up to this long after the close
MIN_OK_FRACTION = 0.8       # a run counts as done when at least this share of tickers updated; otherwise retried

# --- New listings ------------------------------------------------------------
MIN_CHART_DAYS = 200        # with less price history the chart score is held at NEW_LISTING_FIT or below
NEW_LISTING_FIT = 0.5

# --- Liquidity gates (contract is discarded if it fails) -------------------
MIN_OPEN_INTEREST = 100       # short legs / single options
MAX_REL_SPREAD = 0.25         # bid-ask as a fraction of mid (short legs / single options)...
ABS_SPREAD_OK = 0.10          # ...unless the bid-ask is this tight in dollars (cheap options)
LONG_LEG_MIN_OI = 10
LONG_LEG_MAX_REL_SPREAD = 0.50
MAX_COMBO_SPREAD_2 = 1.00     # combined bid-ask, 2-leg spreads
MAX_COMBO_SPREAD_4 = 1.50     # combined bid-ask, iron condors
LIQUIDITY_GREEN_MIN = 0.40    # liquidity score below this caps a card at yellow
LIQUIDITY_CAP = 69

# --- Card colours ------------------------------------------------------------
GREEN_MIN = 70
YELLOW_MIN = 55

CARDS_PER_EXPIRATION = 5   # top-scoring strikes kept per expiration date

# --- Strategy rules ----------------------------------------------------------
STRATEGIES = {
    "cc": {
        "name": "Covered Call",
        "delta_band": (0.25, 0.35), "delta_scan": (0.15, 0.45), "delta_tol": 0.05,  # kept below 0.40 so shares are called away less often
        "dte_band": (30, 45),
        "monthly_yield_target": 0.015,         # 1.5% per 30 days fits the lower delta
        "premium_zero_frac": 0.33,             # premium credit starts at 0.5%/30d
        "weights": {"delta": 20, "dte": 10, "premium": 20, "iv": 15, "technical": 15, "liquidity": 10, "quality": 10},
        "earnings_penalty": 25,
        "chart_caps": [(0.30, 60), (0.45, 69)],
    },
    "csp": {
        "name": "Cash-Secured Put",
        "delta_band": (0.20, 0.30), "delta_scan": (0.10, 0.45), "delta_tol": 0.10,
        "dte_band": (30, 45),
        "monthly_yield_target": 0.02,          # ≥2% of strike
        "weights": {"delta": 15, "dte": 10, "premium": 25, "iv": 15, "technical": 15, "liquidity": 10, "quality": 10},
        "earnings_penalty": 25,
        "chart_caps": [(0.30, 60), (0.45, 69)],
    },
    "bps": {
        "name": "Bull Put Spread",
        "delta_band": (0.20, 0.25), "delta_scan": (0.10, 0.40), "delta_tol": 0.10,
        "dte_band": (45, 60),
        "credit_width": (0.08, 0.25),          # zero credit at 8% of width, full at 25%
        "weights": {"delta": 15, "dte": 10, "premium": 20, "iv": 15, "technical": 20, "liquidity": 15, "quality": 5},
        "earnings_cap": 35,
        "chart_caps": [(0.40, 50), (0.60, 69)],
        "iv_cap": (30, 65),
        "pop_floor": (0.70, 54),               # below 70% probability of profit -> red
    },
    "bcs": {
        "name": "Bear Call Spread",
        "delta_band": (0.20, 0.25), "delta_scan": (0.10, 0.40), "delta_tol": 0.10,
        "dte_band": (45, 60),
        "credit_width": (0.08, 0.25),
        "weights": {"delta": 15, "dte": 10, "premium": 20, "iv": 15, "technical": 20, "liquidity": 15, "quality": 5},
        "earnings_cap": 35,
        "chart_caps": [(0.40, 50), (0.60, 69)],
        "iv_cap": (30, 65),
        "pop_floor": (0.70, 54),               # below 70% probability of profit -> red
    },
    "ic": {
        "name": "Iron Condor",
        "call_delta_band": (0.10, 0.15), "put_delta_band": (0.13, 0.18),
        "call_scan": (0.05, 0.25), "put_scan": (0.07, 0.28), "delta_tol": 0.07,
        "dte_band": (45, 60),
        "credit_width": (0.12, 0.30),
        "weights": {"delta": 15, "dte": 10, "premium": 20, "iv": 15, "technical": 20, "liquidity": 15, "quality": 5},
        "earnings_cap": 35,
        "chart_caps": [(0.40, 50), (0.60, 69)],
        "iv_cap": (35, 65),                    # condors were the weakest strategy in the backtest
        "pop_floor": (0.70, 54),               # below 70% probability of profit -> red
    },
}
STRATEGY_ORDER = ["cc", "csp", "bps", "bcs", "ic"]

# IV Score -> scoring component (IV percentile > 40 ideal, > 30 acceptable for condors)
IV_SCORE_ZERO = 15
IV_SCORE_FULL = 45

# Industries avoided for covered calls (binary event risk: trial results, approvals)
CC_AVOID_INDUSTRY_KEYWORDS = ("Biotechnology", "Drug Manufacturers")


def today_et():
    """Market date in New York — not the machine's local date (a UTC server would roll over at 4-5pm PT)."""
    return datetime.now(ZoneInfo(SCHEDULE_TZ)).date()
