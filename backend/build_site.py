"""Build the static site's data: decide whether an update is due, pull + score, write JSON, persist state.

Run by GitHub Actions every 15 minutes on weekdays; it only does work when an update slot is due:
NYSE trading days only (holidays skipped, early closes respected), first slot at the open + OPEN_DELAY_MIN,
then every SLOT_EVERY_MIN while the market is open. The NYSE calendar works in New York time, so daylight
saving needs no special handling. A slot is marked done in frontend/data/summary.json; a late or failed CI run
is simply retried on the next tick.

    python backend/build_site.py              # update only if a slot is due (what CI runs)
    python backend/build_site.py --force      # update now, whatever the time
    python backend/build_site.py --rescore    # re-score the local raw cache (no network) and rewrite the JSON
    python backend/build_site.py --check      # print the schedule decision and exit
    python backend/build_site.py --force --symbols KO,AAPL
"""
import argparse
import csv
import json
import logging
import math
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

# Use a throwaway working DB unless one is given: all state that must survive lives in state/ (committed).
os.environ.setdefault("OI_DB_PATH", str(Path(tempfile.mkdtemp(prefix="oi-")) / "work.db"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

import exchange_calendars as xcals  # noqa: E402
import pandas as pd  # noqa: E402

from app import config, engine, store, universe  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")
log = logging.getLogger("build")
ET = ZoneInfo(config.SCHEDULE_TZ)
UNIVERSE = "main"
SUMMARY = config.SITE_DATA_DIR / "summary.json"
TICKER_DIR = config.SITE_DATA_DIR / "t"
IV_CSV = config.STATE_DIR / "iv_history.csv"
META_JSON = config.STATE_DIR / "metadata.json"
SUMMARY_KEYS = ("symbol", "name", "sector", "industry", "spot", "change_pct", "earnings_date", "ex_dividend_date",
                "atm_iv", "iv_score", "iv_method", "updated_at")


# ----------------------------------------------------------------------------- schedule
_cal = None


def calendar():
    global _cal
    if _cal is None:
        _cal = xcals.get_calendar("XNYS")
    return _cal


def session_slots(day) -> tuple[list[datetime], datetime] | tuple[list, None]:
    """Update times (ET) for one calendar day, and that day's close. Empty on weekends/holidays."""
    ts = pd.Timestamp(day)
    if not calendar().is_session(ts):
        return [], None
    open_ = calendar().session_open(ts).tz_convert(ET).to_pydatetime()
    close = calendar().session_close(ts).tz_convert(ET).to_pydatetime()
    slots, t = [], open_ + timedelta(minutes=config.OPEN_DELAY_MIN)
    while t < close:
        slots.append(t)
        t += timedelta(minutes=config.SLOT_EVERY_MIN)
    return slots, close


def due_slot(now: datetime):
    """The most recent slot at or before `now` today, or None (not a trading day / before the first slot /
    long after the close)."""
    slots, close = session_slots(now.date())
    if not slots or now > close + timedelta(minutes=config.LATE_GRACE_MIN):
        return None
    past = [s for s in slots if s <= now]
    return past[-1] if past else None


def next_slot(after: datetime):
    """The first slot strictly after `after`, looking ahead up to two weeks."""
    for i in range(15):
        slots, _ = session_slots((after + timedelta(days=i)).date())
        for s in slots:
            if s > after:
                return s
    return None


# ----------------------------------------------------------------------------- state in/out
def load_json(path, default):
    try:
        return json.loads(path.read_text())
    except (FileNotFoundError, json.JSONDecodeError):
        return default


def hydrate_db():
    """Copy committed state (IV history, metadata cache) into the working DB."""
    with store.connect() as c:
        if IV_CSV.exists():
            with open(IV_CSV, newline="") as f:
                rows = [(r["symbol"], r["day"], float(r["atm_iv"])) for r in csv.DictReader(f)]
            c.executemany("INSERT OR REPLACE INTO iv_history (symbol, day, atm_iv) VALUES (?, ?, ?)", rows)
        for sym, m in load_json(META_JSON, {}).items():
            c.execute("INSERT OR REPLACE INTO metadata (symbol, fetched_at, payload) VALUES (?, ?, ?)",
                      (sym, m["fetched_at"], json.dumps(m["payload"])))


def persist_state():
    config.STATE_DIR.mkdir(parents=True, exist_ok=True)
    with store.connect() as c:
        iv = c.execute("SELECT symbol, day, atm_iv FROM iv_history ORDER BY symbol, day").fetchall()
        meta = c.execute("SELECT symbol, fetched_at, payload FROM metadata ORDER BY symbol").fetchall()
    with open(IV_CSV, "w", newline="") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(["symbol", "day", "atm_iv"])
        w.writerows([(r["symbol"], r["day"], f"{r['atm_iv']:.5f}") for r in iv])
    META_JSON.write_text(json.dumps({r["symbol"]: {"fetched_at": r["fetched_at"], "payload": json.loads(r["payload"])}
                                     for r in meta}, indent=1, sort_keys=True) + "\n")


def _compact(v):
    """Round floats so the published JSON stays small (4 decimals is finer than anything the site shows)."""
    if isinstance(v, float):
        return None if not math.isfinite(v) else round(v, 4)
    if isinstance(v, dict):
        return {k: _compact(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [_compact(x) for x in v]
    return v


def write_json(path: Path, obj):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(_compact(obj), separators=(",", ":"), default=str))
    tmp.replace(path)


def summary_row(r):
    return {**{k: r.get(k) for k in SUMMARY_KEYS},
            "trend": r["technicals"]["trend"], "rsi": r["technicals"]["rsi"],
            "strategies": {s: {k: v for k, v in d.items() if k != "cards"} for s, d in r["strategies"].items()}}


# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--force", action="store_true", help="update now even if no slot is due")
    ap.add_argument("--rescore", action="store_true", help="re-score the local raw cache, no network")
    ap.add_argument("--check", action="store_true", help="print the schedule decision only")
    ap.add_argument("--symbols", help="comma-separated subset, e.g. KO,AAPL")
    ap.add_argument("--now", help="pretend it is this ET time (testing), e.g. 2026-12-24T12:00")
    args = ap.parse_args()

    now = datetime.fromisoformat(args.now).replace(tzinfo=ET) if args.now else datetime.now(ET)
    prev = load_json(SUMMARY, {})
    slot = due_slot(now)
    slot_iso = slot.isoformat() if slot else None
    already = slot_iso is not None and prev.get("slot") == slot_iso
    decision = ("run (forced)" if args.force or args.rescore else
                "run" if slot and not already else
                f"skip: slot {slot_iso} already done" if slot else "skip: no update due (market closed or before first slot)")
    log.info("now %s ET · due slot %s · %s", now.strftime("%a %Y-%m-%d %H:%M"), slot_iso, decision)
    if args.check or decision.startswith("skip"):
        return 0

    allowed = universe.tickers_for(UNIVERSE)
    symbols = [s.strip().upper() for s in args.symbols.split(",")] if args.symbols else None
    if symbols and (bad := [s for s in symbols if s not in allowed]):
        log.error("not in the universe: %s", ", ".join(bad))
        return 2

    hydrate_db()
    result = (engine.rescore if args.rescore else engine.refresh)(UNIVERSE, symbols)
    log.info("run result: %s", {k: v for k, v in result.items() if k != "errors"})
    for e in result.get("errors", []):
        log.warning("  %s", e)
    if result.get("ok", 0) == 0:
        log.error("nothing updated — keeping the previous data; the next tick retries")
        return 1  # fails the job, so GitHub emails you
    persist_state()

    # Merge: fresh results replace their ticker; tickers that failed keep their previous data.
    fresh = {r["symbol"]: r for r in store.load_results(UNIVERSE)}
    for sym, r in fresh.items():
        write_json(TICKER_DIR / f"{sym}.json", r)
    old_rows = {row["symbol"]: row for row in prev.get("tickers", [])}
    rows = [summary_row(fresh[s]) if s in fresh else old_rows[s] for s in allowed if s in fresh or s in old_rows]

    total = len(symbols or allowed)
    ok = result.get("ok", 0)
    # The slot counts as done only when most of the universe updated (a --symbols test run never completes it).
    done = ok >= config.MIN_OK_FRACTION * len(allowed)
    generated = datetime.now(timezone.utc).isoformat(timespec="seconds")
    write_json(SUMMARY, {
        "generated_at": generated,
        "kind": "rescore" if args.rescore else "refresh",
        # Only a successful scheduled run marks its slot done; a weak run leaves it open so the next tick retries.
        "slot": slot_iso if (slot and done) else prev.get("slot"),
        "next_update": (next_slot(now) or now).isoformat(),
        "universe": UNIVERSE, "universe_size": len(allowed),
        "last_run": {"ok": ok, "failed": result.get("failed", 0), "total": total, "errors": result.get("errors", [])[:10]},
        "tickers": rows,
    })
    log.info("wrote %s (%d tickers, %d fresh) — slot %s", SUMMARY.relative_to(config.ROOT), len(rows), len(fresh),
             "done" if done else "left open for retry")
    return 0


if __name__ == "__main__":
    sys.exit(main())
