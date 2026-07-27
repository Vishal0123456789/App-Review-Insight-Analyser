"""
Task 2, step 1: fetch the three source pools (Issues, Feature Requests,
What's Working) per the locked design, and print diagnostic counts so we
verify the filter logic against real data before building any synthesis
prompts on top of it.

Run: python3 fetch_task2_pools.py --app_id Zerodha
"""

import argparse
import sqlite3

DB_PATH = "reviews.db"
FEATURE_REQUEST_GATE_PCT = 0.05  # provisional, see one-pager

# Short positive reviews ("good", "nice", "fantastic") carry no usable signal for
# synthesis and inflate Other's frequency. Scoped to positive sentiment only --
# a short NEGATIVE review ("total scam") can still carry real signal even at 2
# words, so it stays included. Applied to Task 2's own calculations only -- does
# NOT touch Task 1's stored classifications, no eval rebuild needed for this.
EXCLUDE_SHORT_POSITIVE = "NOT (sentiment = 'Positive' AND review_length <= 2)"


def get_category_frequencies(conn, app_id):
    total = conn.execute(
        f"SELECT COUNT(*) FROM reviews WHERE app_id = ? AND {EXCLUDE_SHORT_POSITIVE}", (app_id,)
    ).fetchone()[0]
    rows = conn.execute(
        f"SELECT category, COUNT(*) FROM reviews WHERE app_id = ? AND {EXCLUDE_SHORT_POSITIVE} GROUP BY category",
        (app_id,),
    ).fetchall()
    freq = {cat: count / total for cat, count in rows}
    return total, freq


def qualifying_categories(category_freq):
    """Categories that clear the 10% threshold for Medium-severity inclusion in Track 1.
    'Other' is structurally excluded regardless of frequency -- a large Other count
    means many unrelated things, not one widespread coherent issue.
    'Feature request' is structurally excluded -- it has its own dedicated track
    (Track 2) with its own gate, and must never also appear in Track 1 regardless
    of severity, per the locked exclusivity rule."""
    return [cat for cat, pct in category_freq.items() if pct >= 0.10 and cat not in ("Other", "Feature request")]


def fetch_issues_pool(conn, app_id, category_freq):
    """High severity always included, EXCEPT Feature request (full category-identity
    exclusion -- routes to Track 2 unconditionally, regardless of severity).
    Medium included only if its category >= 10% of app total (excluding Other and
    Feature request from ever qualifying for this threshold)."""
    qualifying_medium_categories = qualifying_categories(category_freq)

    rows = conn.execute(
        f"SELECT review_id, category, severity, short_summary, raw_review FROM reviews "
        f"WHERE app_id = ? AND severity = 'High' AND category != 'Feature request' AND {EXCLUDE_SHORT_POSITIVE}",
        (app_id,),
    ).fetchall()

    if qualifying_medium_categories:
        placeholders = ",".join("?" for _ in qualifying_medium_categories)
        medium_rows = conn.execute(
            f"SELECT review_id, category, severity, short_summary, raw_review FROM reviews "
            f"WHERE app_id = ? AND severity = 'Medium' AND category IN ({placeholders}) AND {EXCLUDE_SHORT_POSITIVE}",
            (app_id, *qualifying_medium_categories),
        ).fetchall()
        rows += medium_rows

    return rows


def fetch_feature_request_pool(conn, app_id, total_reviews):
    fr_count = conn.execute(
        f"SELECT COUNT(*) FROM reviews WHERE app_id = ? AND category = 'Feature request' AND {EXCLUDE_SHORT_POSITIVE}",
        (app_id,),
    ).fetchone()[0]

    gate_pct = fr_count / total_reviews if total_reviews else 0
    if gate_pct <= FEATURE_REQUEST_GATE_PCT:
        return [], fr_count, gate_pct  # gate fails, empty pool, still report counts for visibility

    rows = conn.execute(
        f"SELECT review_id, category, severity, short_summary, raw_review FROM reviews "
        f"WHERE app_id = ? AND category = 'Feature request' AND {EXCLUDE_SHORT_POSITIVE}",
        (app_id,),
    ).fetchall()
    return rows, fr_count, gate_pct


def fetch_working_pool(conn, app_id):
    """sentiment == Positive is not sufficient on its own -- a review can be positive
    in tone while describing a real High/Medium-severity issue (severity is
    independent of sentiment by design). Requiring severity == 'Low' too ensures
    mutual exclusivity with Track 1: a review with a real issue attached belongs
    there, not duplicated here under a positive gloss. Feature request is excluded
    unconditionally, same full category-identity reasoning as Track 1 -- a
    positive-toned, low-severity feature request still belongs to Track 2 only."""
    return conn.execute(
        f"SELECT review_id, category, severity, short_summary, raw_review FROM reviews "
        f"WHERE app_id = ? AND sentiment = 'Positive' AND severity = 'Low' "
        f"AND category != 'Feature request' AND {EXCLUDE_SHORT_POSITIVE}",
        (app_id,),
    ).fetchall()


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app_id", required=True)
    args = parser.parse_args()

    conn = sqlite3.connect(DB_PATH)
    total, category_freq = get_category_frequencies(conn, args.app_id)

    print(f"=== {args.app_id}: {total} total reviews ===\n")

    print("Category frequency breakdown:")
    qualifying = qualifying_categories(category_freq)
    for cat, pct in sorted(category_freq.items(), key=lambda x: -x[1]):
        if cat in qualifying:
            flag = " <- qualifies Medium severity for Track 1"
        elif cat in ("Other", "Feature request") and pct >= 0.10:
            flag = f" (excluded from threshold: {cat})"
        else:
            flag = ""
        print(f"  {cat}: {pct:.1%}{flag}")

    issues = fetch_issues_pool(conn, args.app_id, category_freq)
    fr_pool, fr_count, fr_gate_pct = fetch_feature_request_pool(conn, args.app_id, total)
    working = fetch_working_pool(conn, args.app_id)

    print(f"\n--- Track 1: Issues ---")
    print(f"Pool size: {len(issues)} reviews")

    print(f"\n--- Track 2: Feature Requests ---")
    print(f"Feature request category: {fr_count} reviews ({fr_gate_pct:.1%} of total)")
    print(f"Gate (>{FEATURE_REQUEST_GATE_PCT:.0%}): {'PASSES -- track active' if fr_pool else 'FAILS -- track produces no output this run'}")
    if fr_pool:
        print(f"Pool size: {len(fr_pool)} reviews")

    print(f"\n--- Track 3: What's Working ---")
    print(f"Pool size: {len(working)} reviews")

    conn.close()