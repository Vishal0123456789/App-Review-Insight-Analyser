"""
Full pipeline orchestrator: coverage check -> scrape (if needed) -> Task 1
classification -> Task 2 (all three tracks + groundedness). Callable from the
Streamlit UI with a progress_callback for live status updates.

Error handling: scraping/classification failures are hard stops (nothing
downstream can meaningfully run without them). Task 2 track failures degrade
gracefully per-track, same resilience pattern already validated in the
original run_task2_pipeline.py (Day 11) -- one track failing doesn't take
down the others.
"""

import sqlite3
from datetime import datetime, timezone

import scrape_and_store
import scrape_appstore_rss
import scrape_coverage
import classify_task1
import synthesize_issues
import synthesize_feature_requests
import synthesize_working
import check_groundedness

DB_PATH = "reviews.db"


class PipelineError(Exception):
    pass


def run_full_pipeline(app_id, start_date, end_date, progress_callback=None):
    """start_date/end_date: Python date objects. Returns dict with issues/
    feature_requests/working results, each a list (possibly empty)."""
    def notify(msg):
        if progress_callback:
            progress_callback(msg)

    start_str = start_date.strftime("%Y-%m-%d")
    end_str = end_date.strftime("%Y-%m-%d")

    # --- Scraping (skipped if already covered) ---
    if scrape_coverage.is_already_covered(app_id, start_str, end_str):
        notify(f"Reviews for {app_id} ({start_str} to {end_str}) already scraped -- skipping.")
    else:
        try:
            conn = sqlite3.connect(DB_PATH)
            scrape_and_store.init_db(conn)

            notify(f"Scraping Google Play reviews for {app_id}...")
            google_package = scrape_and_store.get_app_config(conn, app_id)
            gp_start = datetime.strptime(start_str, "%Y-%m-%d")
            gp_end = datetime.strptime(end_str, "%Y-%m-%d").replace(hour=23, minute=59, second=59)
            gp_rows = scrape_and_store.scrape_google_play(app_id, google_package, gp_start, gp_end)
            scrape_and_store.store(conn, gp_rows)
            notify(f"  {len(gp_rows)} Google Play reviews found.")

            notify(f"Scraping App Store reviews for {app_id}...")
            apple_app_id, apple_country = scrape_appstore_rss.get_app_config(conn, app_id)
            as_start = datetime.strptime(start_str, "%Y-%m-%d").replace(tzinfo=timezone.utc)
            as_end = datetime.strptime(end_str, "%Y-%m-%d").replace(hour=23, minute=59, second=59, tzinfo=timezone.utc)
            as_rows = scrape_appstore_rss.fetch_apple_rss(app_id, apple_app_id, apple_country, as_start, as_end)
            scrape_appstore_rss.store(conn, as_rows)
            notify(f"  {len(as_rows)} App Store reviews found.")
            conn.close()

            scrape_coverage.record_coverage(app_id, start_str, end_str)
        except Exception as e:
            raise PipelineError(f"Scraping failed: {e}")

    # --- Task 1: classification (hard stop if this fails -- Task 2 needs it) ---
    try:
        notify("Running Task 1 classification...")
        processed, failed_batches = classify_task1.run_classification(app_id, progress_callback=notify)
        notify(f"Classification done: {processed} reviews classified, {failed_batches} batches failed to parse.")
    except Exception as e:
        raise PipelineError(f"Task 1 classification failed: {e}")

    # --- Task 2: three tracks, each degrades gracefully on its own ---
    results = {"issues": [], "feature_requests": [], "working": []}
    track_errors = {"issues": None, "feature_requests": None, "working": None}

    try:
        notify("Synthesizing Issues...")
        issues_actionables, issues_error = synthesize_issues.run_issues(app_id)
        if issues_error:
            track_errors["issues"] = issues_error
            notify(f"Issues track had a technical failure: {issues_error}")
        elif issues_actionables:
            results["issues"] = check_groundedness.run_groundedness_check(app_id, "issues", issues_actionables)
    except Exception as e:
        track_errors["issues"] = str(e)
        notify(f"Issues track failed (continuing with other tracks): {e}")

    try:
        notify("Synthesizing Feature Requests...")
        fr_actionables, fr_error = synthesize_feature_requests.run_feature_requests(app_id)
        if fr_error:
            track_errors["feature_requests"] = fr_error
            notify(f"Feature Requests track had a technical failure: {fr_error}")
        elif fr_actionables:
            results["feature_requests"] = check_groundedness.run_groundedness_check(app_id, "feature_requests", fr_actionables)
    except Exception as e:
        track_errors["feature_requests"] = str(e)
        notify(f"Feature Requests track failed (continuing with other tracks): {e}")

    try:
        notify("Synthesizing What's Working...")
        working_actionables, working_error = synthesize_working.run_working(app_id)
        if working_error:
            track_errors["working"] = working_error
            notify(f"What's Working track had a technical failure: {working_error}")
        elif working_actionables:
            results["working"] = check_groundedness.run_groundedness_check(app_id, "working", working_actionables)
    except Exception as e:
        track_errors["working"] = str(e)
        notify(f"What's Working track failed (continuing with other tracks): {e}")

    notify("Pipeline complete.")
    return results, track_errors