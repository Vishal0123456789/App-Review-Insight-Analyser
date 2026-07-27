"""
Task 2, Track 1: Issues synthesis. Takes the fetched Issues pool (from
fetch_task2_pools.py) and synthesizes up to 3-5 ranked, cited actionables.

Testing plan: this script's INPUT_MODE flag lets us compare summary-based vs.
raw-review-based synthesis with the same model, per the locked testing plan.
"""

import sqlite3
import json
import argparse
import random
import task2_common as tc

DB_PATH = tc.DB_PATH
INPUT_MODE = "summary"  # LOCKED (Day 9): comparison showed raw review text gives negligible
# quality difference (~1.5pt citation-level accuracy, within noise) at meaningfully higher
# token cost. See design_evolution_log.md Section 19 for the full comparison.

ISSUES_SYNTHESIS_PROMPT = """You are synthesizing app review data into actionable items for a Product Manager.

You will receive a pool of reviews, each with a review_id, category, severity, and review text.
Your job: identify up to 3-5 DISTINCT, real, recurring issues represented in this pool.

TONE: each actionable should read as something to FIX, not a restatement of the complaint. Do not
just describe the symptom (e.g. "Users experiencing chart loading issues"). Frame it as the action
needed (e.g. "Fix chart reliability -- multiple users report charts failing to load, particularly
after recent updates"). The title should name the fix direction, not just the symptom category.

RULES:
- Output a CEILING of 3-5 actionables, NEVER a floor. If the evidence only supports 1-2 distinct
  real issues, output only those. If it supports zero coherent issues, output an empty list. Do
  NOT pad output to reach a target count -- a fabricated or stretched actionable is worse than a
  short list.
- Every actionable MUST cite specific review_ids that support it. Cite UP TO 10 representative
  review_ids, even if more reviews support the pattern -- do not cite every single supporting
  review. Use affected_count to report the true total magnitude separately from the citation list.
  Do not cite a review_id unless that review genuinely supports the claim being made.
- PRIORITY RULE: when multiple candidate issues compete for a limited output slot, prefer an
  issue from a NAMED category (e.g. Charting, Customer support, Payment) over one built primarily
  from "Other"-category reviews. A named-category issue represents a specific, addressable problem;
  an Other-sourced pattern is inherently less certain to be one coherent issue rather than several
  unrelated ones coincidentally grouped together. Only surface an Other-sourced actionable if it
  is clearly a single coherent, well-evidenced pattern AND there are not enough named-category
  candidates to fill the available slots.
- AGGREGATE SEVERITY RULE: if ANY review supporting an actionable has severity High, label that
  actionable High -- even if most supporting reviews are Medium. Otherwise, label it Medium. This
  is deliberate: a genuinely severe individual case should not get diluted into "Medium" just
  because more numerous milder complaints share the same underlying pattern.
- Output order does not matter -- ranking is applied afterward, deterministically, in code.
- affected_count must be an honest, accurate count of the supporting_review_ids -- this number is
  shown directly to the PM so they can weigh reach against severity themselves (the model does not
  have visibility into fix difficulty, business priority, or other factors a PM would also weigh --
  report severity and reach accurately and separately, do not attempt to blend them into one score).
- Each actionable needs: a fix-oriented title, a 1-2 sentence description framed as what needs
  fixing, the severity level, the supporting review_ids, and an accurate affected-review count.

Output ONLY a JSON array, this exact shape, no other text:
[{"title": "...", "description": "...", "severity": "High|Medium", "supporting_review_ids": ["...", "..."], "affected_count": N}, ...]
If no coherent issue is found, output an empty array: []
"""


def fetch_issues_text(conn, app_id, review_ids, mode):
    placeholders = ",".join("?" for _ in review_ids)
    field = "short_summary" if mode == "summary" else "raw_review"
    rows = conn.execute(
        f"SELECT review_id, category, severity, {field} FROM reviews WHERE review_id IN ({placeholders})",
        review_ids,
    ).fetchall()
    return rows


def build_pool_text(rows):
    lines = []
    for review_id, category, severity, text in rows:
        lines.append(f"review_id: {review_id} | category: {category} | severity: {severity} | text: {text}")
    return "\n".join(lines)


def run_issues(app_id, max_retries=2):
    """Callable entry point -- returns (actionables, technical_error). technical_error
    is None on success (including genuine zero-actionables), or a string describing
    what went wrong -- callers must NOT treat an empty list alone as 'nothing found',
    since that's indistinguishable from a real parsing failure without this signal."""
    import fetch_task2_pools as fp

    conn = sqlite3.connect(DB_PATH)
    total, category_freq = fp.get_category_frequencies(conn, app_id)
    issues_rows = fp.fetch_issues_pool(conn, app_id, category_freq)
    review_ids = [r[0] for r in issues_rows]

    print(f"Track 1 pool: {len(review_ids)} reviews. Input mode: {INPUT_MODE}. Model: {tc.MODEL}")

    text_rows = fetch_issues_text(conn, app_id, review_ids, INPUT_MODE)

    last_error = None
    for attempt in range(max_retries + 1):
        # temperature stays 0 always -- reproducibility matters more than avoiding
        # a retry. Instead, retries shuffle review order (seeded by attempt number,
        # so a replay of this exact failure is itself reproducible) -- gives a
        # genuinely different token sequence a chance to avoid whatever specific
        # pattern caused the stuck truncation, without sacrificing determinism.
        ordered_rows = list(text_rows)
        if attempt > 0:
            random.Random(attempt).shuffle(ordered_rows)
        pool_text = build_pool_text(ordered_rows)

        raw_output = tc.synthesize(ISSUES_SYNTHESIS_PROMPT, pool_text)
        print("\nRaw output:\n", raw_output)

        try:
            actionables = json.loads(raw_output)
            actionables = tc.validate_citations(actionables, review_ids)

            severity_rank = {"High": 0, "Medium": 1}
            actionables.sort(key=lambda a: (severity_rank.get(a.get("severity"), 99), -a.get("affected_count", 0)))

            print(f"\nParsed {len(actionables)} actionables (sorted deterministically):")
            for a in actionables:
                print(f"\n  [{a['severity']}] {a['title']}")
                print(f"    {a['description']}")
                print(f"    Supported by {len(a['supporting_review_ids'])} reviews, est. affected: {a.get('affected_count', '?')}")

            output_file = f"actionables_{app_id}_issues.json"
            with open(output_file, "w") as f:
                json.dump(actionables, f, indent=2)
            print(f"\nSaved to {output_file}")
            conn.close()
            return actionables, None
        except json.JSONDecodeError:
            last_error = f"Model output could not be parsed as JSON (attempt {attempt + 1}/{max_retries + 1}): {raw_output[:150]}"
            print(f"\n({last_error} -- {'retrying' if attempt < max_retries else 'giving up'})")

    conn.close()
    return [], last_error


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app_id", required=True)
    args = parser.parse_args()
    run_issues(args.app_id)