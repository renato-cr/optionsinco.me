"""SQLite persistence: latest results per ticker, daily IV history (for real IV rank later), metadata cache, run log."""
import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timezone

from . import config

_lock = threading.Lock()

SCHEMA = """
CREATE TABLE IF NOT EXISTS results (
    universe TEXT, symbol TEXT, run_id INTEGER, payload TEXT,
    PRIMARY KEY (universe, symbol)
);
CREATE TABLE IF NOT EXISTS iv_history (
    symbol TEXT, day TEXT, atm_iv REAL,
    PRIMARY KEY (symbol, day)
);
CREATE TABLE IF NOT EXISTS metadata (
    symbol TEXT PRIMARY KEY, fetched_at TEXT, payload TEXT
);
CREATE TABLE IF NOT EXISTS runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT, universe TEXT, started_at TEXT, finished_at TEXT,
    status TEXT, ok INTEGER DEFAULT 0, failed INTEGER DEFAULT 0, message TEXT
);
"""


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def connect():
    config.DATA_DIR.mkdir(parents=True, exist_ok=True)
    with _lock:
        conn = sqlite3.connect(config.DB_PATH)
        conn.row_factory = sqlite3.Row
        try:
            conn.executescript(SCHEMA)
            yield conn
            conn.commit()
        finally:
            conn.close()


# --- runs ---------------------------------------------------------------------
def start_run(universe: str) -> int:
    with connect() as c:
        cur = c.execute("INSERT INTO runs (universe, started_at, status) VALUES (?, ?, 'running')", (universe, now_iso()))
        return cur.lastrowid


def finish_run(run_id: int, status: str, ok: int, failed: int, message: str = ""):
    with connect() as c:
        c.execute("UPDATE runs SET finished_at=?, status=?, ok=?, failed=?, message=? WHERE id=?",
                  (now_iso(), status, ok, failed, message, run_id))


def last_run(universe: str, finished_only: bool = False):
    q = "SELECT * FROM runs WHERE universe=?" + (" AND status!='running'" if finished_only else "") + " ORDER BY id DESC LIMIT 1"
    with connect() as c:
        row = c.execute(q, (universe,)).fetchone()
        return dict(row) if row else None


def mark_stale_runs():
    """A run left 'running' by a crashed process is marked failed at startup."""
    with connect() as c:
        c.execute("UPDATE runs SET status='aborted', finished_at=? WHERE status='running'", (now_iso(),))


# --- results ------------------------------------------------------------------
def save_result(universe: str, symbol: str, run_id: int, payload: dict):
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO results (universe, symbol, run_id, payload) VALUES (?, ?, ?, ?)",
                  (universe, symbol, run_id, json.dumps(payload, default=str)))


def load_results(universe: str) -> list[dict]:
    with connect() as c:
        rows = c.execute("SELECT payload FROM results WHERE universe=? ORDER BY symbol", (universe,)).fetchall()
        return [json.loads(r["payload"]) for r in rows]


def load_result(universe: str, symbol: str):
    with connect() as c:
        row = c.execute("SELECT payload FROM results WHERE universe=? AND symbol=?", (universe, symbol)).fetchone()
        return json.loads(row["payload"]) if row else None


# --- IV history -----------------------------------------------------------------
def record_iv(symbol: str, day: str, atm_iv: float):
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO iv_history (symbol, day, atm_iv) VALUES (?, ?, ?)", (symbol, day, atm_iv))


def iv_history(symbol: str, days: int = 365) -> list[float]:
    with connect() as c:
        rows = c.execute("SELECT atm_iv FROM iv_history WHERE symbol=? ORDER BY day DESC LIMIT ?", (symbol, days)).fetchall()
        return [r["atm_iv"] for r in rows]


# --- metadata cache -----------------------------------------------------------
def get_metadata(symbol: str):
    with connect() as c:
        row = c.execute("SELECT fetched_at, payload FROM metadata WHERE symbol=?", (symbol,)).fetchone()
        if not row:
            return None, None
        return datetime.fromisoformat(row["fetched_at"]), json.loads(row["payload"])


def save_metadata(symbol: str, payload: dict):
    with connect() as c:
        c.execute("INSERT OR REPLACE INTO metadata (symbol, fetched_at, payload) VALUES (?, ?, ?)",
                  (symbol, now_iso(), json.dumps(payload, default=str)))
