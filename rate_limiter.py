"""
Global rate limiter: max RUNS_PER_WINDOW analysis runs per rolling WINDOW_HOURS
window, across ALL apps combined -- protects the shared API budget, which is
consumed identically regardless of which app is being analyzed.

Persisted in the same reviews.db SQLite file as everything else. Known caveat,
already flagged in design_evolution_log.md: if the hosting platform wipes local
files on redeploy, this resets too -- but that's only triggerable by the
developer redeploying, not by public users, so the practical abuse risk is low.
"""

import sqlite3
from datetime import datetime, timedelta

import os
from dotenv import load_dotenv

load_dotenv()

DB_PATH = "reviews.db"

# PRODUCTION_RUNS_PER_WINDOW is the real, locked limit for live deployment (design_evolution_log.md
# Section 36). RUNS_PER_WINDOW defaults to that safe value -- it's only raised for local development
# testing via an explicit opt-in env var (set in your LOCAL .env only). Deliberately NOT a raw value
# swap: since Streamlit Community Cloud secrets are configured separately from your local .env, a
# fresh deployment automatically falls back to the safe default unless this is explicitly re-set
# there too -- no risk of silently shipping the higher limit by forgetting to revert a hardcoded number.
PRODUCTION_RUNS_PER_WINDOW = 5
RUNS_PER_WINDOW = int(os.environ.get("DEV_RUN_LIMIT", PRODUCTION_RUNS_PER_WINDOW))
WINDOW_HOURS = 24


def _ensure_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS run_log (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            run_timestamp TEXT NOT NULL,
            app_id TEXT
        )
    """)
    conn.commit()


def check_rate_limit():
    """Returns (allowed: bool, runs_used: int, runs_remaining: int, reset_info: str)."""
    conn = sqlite3.connect(DB_PATH)
    _ensure_table(conn)

    cutoff = (datetime.utcnow() - timedelta(hours=WINDOW_HOURS)).isoformat()
    rows = conn.execute(
        "SELECT run_timestamp FROM run_log WHERE run_timestamp > ? ORDER BY run_timestamp ASC", (cutoff,)
    ).fetchall()
    conn.close()

    runs_used = len(rows)
    runs_remaining = max(0, RUNS_PER_WINDOW - runs_used)
    allowed = runs_used < RUNS_PER_WINDOW

    reset_info = ""
    if not allowed and rows:
        oldest_run = datetime.fromisoformat(rows[0][0])
        reset_time = oldest_run + timedelta(hours=WINDOW_HOURS)
        minutes_until_reset = max(0, int((reset_time - datetime.utcnow()).total_seconds() / 60))
        reset_info = f"Next slot opens in ~{minutes_until_reset} minutes (at {reset_time.strftime('%H:%M UTC')})"

    return allowed, runs_used, runs_remaining, reset_info


def log_run(app_id):
    """Call this ONLY once a run actually starts, not just when the button is clicked."""
    conn = sqlite3.connect(DB_PATH)
    _ensure_table(conn)
    conn.execute(
        "INSERT INTO run_log (run_timestamp, app_id) VALUES (?, ?)",
        (datetime.utcnow().isoformat(), app_id),
    )
    conn.commit()
    conn.close()


if __name__ == "__main__":
    # Quick manual check -- run this directly to see current rate-limit status
    allowed, used, remaining, reset_info = check_rate_limit()
    print(f"Runs used in last {WINDOW_HOURS}h: {used}/{RUNS_PER_WINDOW}")
    print(f"Runs remaining: {remaining}")
    print(f"Allowed to run now: {allowed}")
    if reset_info:
        print(reset_info)