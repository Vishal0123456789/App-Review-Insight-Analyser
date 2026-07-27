"""
Task 2, Track 2: Feature Request synthesis. Only runs if the pool already
passed the >5% gate (fetch_task2_pools.fetch_feature_request_pool returns
an empty list if the gate fails -- this script just reflects that).

Ranking rule: severity (High > Medium > Low) computed from the ACTUAL stored
severity of each theme's cited reviews (not asked of the model -- it's already
ground truth in the DB), then by count of Negative-sentiment supporting
reviews (more negative = higher priority), then by affected_count.
"""

import sqlite3
import json
import argparse
import random
import task2_common as tc
import fetch_task2_pools as fp

FEATURE_REQUEST_PROMPT = f"""You are synthesizing app review data into feature request themes for a Product Manager.

You will receive a pool of reviews, all category "Feature request", each with review_id, severity,
and review text (a feature request's severity reflects how much friction the MISSING feature
causes today -- see the locked severity rubric).

Your job: identify up to 3 DISTINCT, real, recurring requested capabilities or themes.

RULES:
- Output a CEILING of 3 themes, NEVER a floor. If evidence only supports 1-2 distinct themes,
  output only those. If it supports zero coherent themes, output an empty list. Do NOT pad to
  reach a target count.
- Title should NAME the requested capability (e.g. "Add US stock market access"), not just
  restate "feature request theme."
- Cite UP TO {tc.MAX_CITATIONS_PER_ACTIONABLE} representative review_ids per theme. Do not cite
  a review_id unless that review genuinely requests this specific theme.
- Report an accurate affected_count (total reviews requesting this, even if you only cited a sample).
- Do NOT self-report severity or sentiment -- these will be looked up from the actual data.

Output ONLY a JSON array, this exact shape, no other text:
[{{"title": "...", "description": "...", "supporting_review_ids": ["...", "..."], "affected_count": N}}, ...]
If no coherent theme is found, output an empty array: []
"""


def rank_themes(conn, themes):
    severity_rank = {"High": 0, "Medium": 1, "Low": 2}
    for theme in themes:
        meta = tc.lookup_severity_sentiment(conn, theme["supporting_review_ids"])
        severities = [m["severity"] for m in meta.values()]
        sentiments = [m["sentiment"] for m in meta.values()]
        theme["_highest_severity"] = min((severity_rank.get(s, 99) for s in severities), default=99)
        theme["_negative_count"] = sum(1 for s in sentiments if s == "Negative")
    themes.sort(key=lambda t: (t["_highest_severity"], -t["_negative_count"], -t.get("affected_count", 0)))
    for t in themes:
        del t["_highest_severity"]
        del t["_negative_count"]
    return themes


def run_feature_requests(app_id, max_retries=2):
    """Callable entry point -- returns (themes, technical_error). technical_error
    is None for legitimate empty cases (gate fails, or genuinely zero coherent
    themes found) -- only set on an actual parsing failure, so callers can
    distinguish a real problem from an expected, already-explained empty result."""
    conn = sqlite3.connect(tc.DB_PATH)
    total, category_freq = fp.get_category_frequencies(conn, app_id)
    fr_pool, fr_count, gate_pct = fp.fetch_feature_request_pool(conn, app_id, total)

    print(f"Feature Request pool for {app_id}: {fr_count} reviews ({gate_pct:.1%} of total)")
    if not fr_pool:
        print(f"Gate (>{fp.FEATURE_REQUEST_GATE_PCT:.0%}) FAILS -- no output this run.")
        tc.save_actionables(app_id, "feature_requests", [])
        conn.close()
        return [], None

    print(f"Gate PASSES -- {len(fr_pool)} reviews in pool.")
    review_ids = [r[0] for r in fr_pool]
    text_rows = tc.fetch_review_text(conn, review_ids, mode="summary")

    last_error = None
    for attempt in range(max_retries + 1):
        ordered_rows = list(text_rows)
        if attempt > 0:
            random.Random(attempt).shuffle(ordered_rows)
        pool_text = tc.build_pool_text(ordered_rows)

        raw_output = tc.synthesize(FEATURE_REQUEST_PROMPT, pool_text)
        print("\nRaw output:\n", raw_output)

        try:
            themes = json.loads(raw_output)
            themes = tc.validate_citations(themes, review_ids)
            themes = rank_themes(conn, themes)
            print(f"\nParsed {len(themes)} themes (ranked by severity, then negative-sentiment count):")
            for t in themes:
                print(f"\n  {t['title']}")
                print(f"    {t['description']}")
                print(f"    Supported by {len(t['supporting_review_ids'])} cited reviews, est. affected: {t.get('affected_count', '?')}")

            output_file = tc.save_actionables(app_id, "feature_requests", themes)
            print(f"\nSaved to {output_file}")
            conn.close()
            return themes, None
        except json.JSONDecodeError:
            last_error = f"Model output could not be parsed as JSON (attempt {attempt + 1}/{max_retries + 1}): {raw_output[:150]}"
            print(f"\n({last_error} -- {'retrying' if attempt < max_retries else 'giving up'})")

    conn.close()
    return [], last_error


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app_id", required=True)
    args = parser.parse_args()
    run_feature_requests(args.app_id)