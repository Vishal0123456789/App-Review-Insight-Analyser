"""
App Store RSS scraper -- generic across any app in app_registry.

Run: python scrape_appstore_rss.py --app_id Zerodha --start 2026-06-01 --end 2026-06-30
"""

import argparse
import sqlite3
import hashlib
import time
import requests
from datetime import datetime, timezone

DB_PATH = "reviews.db"
RSS_URL = "https://itunes.apple.com/{country}/rss/customerreviews/page={page}/id={app_id}/sortby=mostrecent/json"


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
    row = conn.execute(
        "SELECT apple_app_id, apple_country FROM app_registry WHERE app_id = ?", (app_id,)
    ).fetchone()
    if not row:
        raise ValueError(f"'{app_id}' not found in app_registry. Add it via setup_app_registry.py first.")
    return row[0], row[1]


def stable_hash_id(app_id, platform, username, date, text):
    raw = f"{username}|{date}|{text}"
    h = hashlib.sha256(raw.encode("utf-8")).hexdigest()[:8]
    return f"{app_id}_{platform}_{h}"


def fetch_apple_rss(app_id, apple_app_id, country, start_date, end_date, max_pages=15):
    rows = []
    stop = False
    for page in range(1, max_pages + 1):
        if stop:
            break
        url = RSS_URL.format(country=country, page=page, app_id=apple_app_id)
        resp = requests.get(url, headers={"User-Agent": "Mozilla/5.0"})
        if resp.status_code != 200:
            print(f"  Page {page}: HTTP {resp.status_code}, stopping.")
            break
        try:
            data = resp.json()
        except ValueError:
            print(f"  Page {page}: non-JSON response, stopping.")
            break

        entries = data.get("feed", {}).get("entry", [])
        if not entries:
            print(f"  Page {page}: no entries, stopping.")
            break

        for e in entries:
            try:
                review_date = datetime.fromisoformat(e["updated"]["label"]).astimezone(timezone.utc)
            except (KeyError, ValueError):
                continue

            if review_date < start_date:
                stop = True
                break
            if review_date > end_date:
                continue

            username = e.get("author", {}).get("name", {}).get("label", "")
            content = e.get("content", {}).get("label", "")
            rating = e.get("im:rating", {}).get("label", None)

            review_id = stable_hash_id(app_id, "AppStore", username, review_date.isoformat(), content)
            rows.append((
                review_id, app_id, int(rating) if rating else None, review_date.isoformat(),
                "AppStore", None, content, len(content.split()),
                None, None, None, None, None,
            ))

        print(f"  Page {page}: {len(entries)} entries, {len(rows)} collected so far.")
        time.sleep(1)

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

    start_date = datetime.strptime(args.start, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    end_date = datetime.strptime(args.end, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)

    conn = sqlite3.connect(DB_PATH)
    init_db(conn)
    apple_app_id, apple_country = get_app_config(conn, args.app_id)

    print(f"Fetching App Store reviews for {args.app_id} (id={apple_app_id})...")
    rows = fetch_apple_rss(args.app_id, apple_app_id, apple_country, start_date, end_date)
    store(conn, rows)

    total = conn.execute("SELECT COUNT(*) FROM reviews WHERE app_id = ?", (args.app_id,)).fetchone()[0]
    print(f"\nApp Store reviews stored this run: {len(rows)}")
    print(f"Total stored for {args.app_id}: {total}")
    conn.close()