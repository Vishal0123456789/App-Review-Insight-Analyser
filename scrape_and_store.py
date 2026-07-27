"""
Google Play scraper -- generic across any app in app_registry.

Run: python scrape_and_store.py --app_id Zerodha --start 2026-06-01 --end 2026-06-30
Requires app_registry to already contain this app_id (run setup_app_registry.py first).
"""

import argparse
import sqlite3
from datetime import datetime
from google_play_scraper import Sort, reviews

DB_PATH = "reviews.db"


def init_db(conn):
    conn.execute("""
        CREATE TABLE IF NOT EXISTS reviews (
            review_id TEXT PRIMARY KEY,
            app_id TEXT,
            rating INTEGER,
            date TEXT,
            platform TEXT,
            language TEXT,
            raw_review TEXT,
            review_length INTEGER,
            short_summary TEXT,
            category TEXT,
            severity TEXT,
            severity_override_flag INTEGER,
            sentiment TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS app_categories (
            app_id TEXT PRIMARY KEY,
            category_list TEXT,
            extension_categories TEXT
        )
    """)
    conn.execute("""
        CREATE TABLE IF NOT EXISTS app_registry (
            app_id TEXT PRIMARY KEY,
            google_package TEXT,
            apple_app_id TEXT,
            apple_country TEXT
        )
    """)
    conn.commit()


def get_app_config(conn, app_id):
    row = conn.execute("SELECT google_package FROM app_registry WHERE app_id = ?", (app_id,)).fetchone()
    if not row:
        raise ValueError(f"'{app_id}' not found in app_registry. Add it via setup_app_registry.py first.")
    return row[0]


def scrape_google_play(app_id, google_package, start_date, end_date):
    print(f"Scraping Google Play for {app_id} ({google_package})...")
    result, _ = reviews(google_package, lang="en", country="in", sort=Sort.NEWEST, count=2000)

    rows = []
    for r in result:
        review_date = r["at"]
        if not (start_date <= review_date <= end_date):
            continue
        review_id = f"{app_id}_GooglePlay_{r['reviewId'][:12]}"
        content = r["content"] or ""
        rows.append((
            review_id, app_id, r["score"], review_date.isoformat(), "GooglePlay",
            None, content, len(content.split()),
            None, None, None, None, None,
        ))
    print(f"  {len(rows)} reviews in date window.")
    return rows


def store(conn, rows):
    conn.executemany("""
        INSERT OR IGNORE INTO reviews
        (review_id, app_id, rating, date, platform, language, raw_review, review_length,
         short_summary, category, severity, severity_override_flag, sentiment)
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
    """, rows)
    conn.commit()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app_id", required=True)
    parser.add_argument("--start", required=True, help="YYYY-MM-DD")
    parser.add_argument("--end", required=True, help="YYYY-MM-DD")
    args = parser.parse_args()

    start_date = datetime.strptime(args.start, "%Y-%m-%d")
    end_date = datetime.strptime(args.end, "%Y-%m-%d").replace(hour=23, minute=59, second=59)

    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    google_package = get_app_config(conn, args.app_id)

    rows = scrape_google_play(args.app_id, google_package, start_date, end_date)
    store(conn, rows)

    total = conn.execute("SELECT COUNT(*) FROM reviews WHERE app_id = ?", (args.app_id,)).fetchone()[0]
    print(f"\nTotal stored for {args.app_id}: {total}")
    conn.close()