"""
Task 2, Track 3: What's Working synthesis. Pool is already severity=Low,
sentiment=Positive only (by fetch_task2_pools.fetch_working_pool's definition),
so there's no severity/sentiment dimension left to rank by -- just affected_count.
"""

import sqlite3
import json
import argparse
import random
import task2_common as tc
import fetch_task2_pools as fp

WORKING_PROMPT = f"""You are synthesizing app review data into positive themes for a Product Manager --
"what's working well" signal, so the team knows what NOT to accidentally break, and what's
resonating with users.

You will receive a pool of positive-sentiment, low-severity reviews (nothing wrong reported),
each with review_id and review text.

Your job: identify up to 3 DISTINCT, real, recurring themes about what users like.

RULES:
- Output a CEILING of 3 themes, NEVER a floor. If evidence only supports 1-2 distinct themes,
  output only those. Do NOT pad to reach a target count.
- Title should name the specific thing being praised (e.g. "Users value low brokerage fees"),
  not a generic "positive feedback" restatement.
- Cite UP TO {tc.MAX_CITATIONS_PER_ACTIONABLE} representative review_ids per theme. Do not cite
  a review_id unless that review genuinely supports this specific theme.
- Report an accurate affected_count (total reviews on this theme, even if you only cited a sample).

Output ONLY a JSON array, this exact shape, no other text:
[{{"title": "...", "description": "...", "supporting_review_ids": ["...", "..."], "affected_count": N}}, ...]
If no coherent theme is found, output an empty array: []
"""


def run_working(app_id, max_retries=2):
    """Callable entry point -- returns (themes, technical_error), same
    distinguishing pattern as the other two tracks."""
    conn = sqlite3.connect(tc.DB_PATH)
    working_pool = fp.fetch_working_pool(conn, app_id)

    print(f"What's Working pool for {app_id}: {len(working_pool)} reviews")
    review_ids = [r[0] for r in working_pool]
    text_rows = tc.fetch_review_text(conn, review_ids, mode="summary")

    last_error = None
    for attempt in range(max_retries + 1):
        ordered_rows = list(text_rows)
        if attempt > 0:
            random.Random(attempt).shuffle(ordered_rows)
        pool_text = tc.build_pool_text(ordered_rows)

        raw_output = tc.synthesize(WORKING_PROMPT, pool_text)
        print("\nRaw output:\n", raw_output)

        try:
            themes = json.loads(raw_output)
            themes = tc.validate_citations(themes, review_ids)
            themes.sort(key=lambda t: -t.get("affected_count", 0))
            print(f"\nParsed {len(themes)} themes (ranked by affected_count):")
            for t in themes:
                print(f"\n  {t['title']}")
                print(f"    {t['description']}")
                print(f"    Supported by {len(t['supporting_review_ids'])} cited reviews, est. affected: {t.get('affected_count', '?')}")

            output_file = tc.save_actionables(app_id, "working", themes)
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
    run_working(args.app_id)