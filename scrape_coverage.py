"""
Tracks which app + date-ranges have already been scraped, so a repeat request
for the same range skips re-scraping entirely (not just avoiding duplicate rows
at insert time, which the scrapers already do via INSERT OR IGNORE).

Simple, safe version: skip only if the requested range is FULLY contained
within a single previously-recorded range. Partial overlap still re-scrapes
the whole requested range (safe, since row-level INSERT OR IGNORE prevents
actual duplicates) -- not computing delta ranges, deliberately kept simple.
"""

import sqlite3

DB_PATH = "reviews.db"


def _ensure_table(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS scrape_coverage (
            id INTEGER PRIMARY KEY AUTOINCREMENT,
            app_id TEXT NOT NULL,
            start_date TEXT NOT NULL,
            end_date TEXT NOT NULL,
            scraped_at TEXT NOT NULL
        )
    """)
    conn.commit()


def is_already_covered(app_id, start_date, end_date):
    """start_date/end_date: date strings 'YYYY-MM-DD'. Returns True if fully covered."""
    conn = sqlite3.connect(DB_PATH)
    _ensure_table(conn)
    row = conn.execute(
        "SELECT 1 FROM scrape_coverage WHERE app_id = ? AND start_date <= ? AND end_date >= ? LIMIT 1",
        (app_id, start_date, end_date),
    ).fetchone()
    conn.close()
    return row is not None


def record_coverage(app_id, start_date, end_date):
    from datetime import datetime
    conn = sqlite3.connect(DB_PATH)
    _ensure_table(conn)
    conn.execute(
        "INSERT INTO scrape_coverage (app_id, start_date, end_date, scraped_at) VALUES (?, ?, ?, ?)",
        (app_id, start_date, end_date, datetime.utcnow().isoformat()),
    )
    conn.commit()
    conn.close()