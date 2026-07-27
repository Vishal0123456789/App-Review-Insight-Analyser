"""
Task 2 groundedness check: takes synthesize_issues.py's output, verifies each
actionable against the RAW review text of its cited IDs (not summaries -- per
the locked design, verification must trace to true source to avoid
summary-drift risk). Uses a DIFFERENT model than the generator to avoid
self-preference bias.

Run: python3 check_groundedness.py --app_id Zerodha
(Reads actionables from actionables.json -- paste synthesize_issues.py's
parsed JSON array into that file in the same folder before running.)
"""

import sqlite3
import json
import argparse
import time
import task2_common as tc

DB_PATH = tc.DB_PATH
JUDGE_MODEL = "openai/gpt-oss-120b"  # FIXED for the whole llama-3.3-70b-versatile vs gemini-3.5-flash comparison -- different from both, chosen once rather than swapped per-round (see design_evolution_log.md for why swapping per-round was itself a confound)
JUDGE_PROVIDER = "groq"

JUDGE_PROMPT = """You are fact-checking a claim against evidence. You will receive an ACTIONABLE
(a claim about a pattern in app reviews) and a list of REVIEW EXCERPTS cited as its support.

Evaluate EACH cited excerpt INDIVIDUALLY and SEPARATELY. For each one, ask only: does THIS SPECIFIC
excerpt support the actionable's claim? Do not let other excerpts in the list influence this
judgment -- a review that clearly does NOT discuss the actionable's topic must be marked as not
supporting it, even if most of the other cited reviews do support the claim.

Output ONLY a JSON array, one object per cited review_id, this exact shape, no other text:
[{"review_id": "...", "supports_claim": true or false, "note": "<one short sentence>"}, ...]
"""


MINOR_NOTE_THRESHOLD = 0.80  # PROVISIONAL (Day 12) -- actionables with >=80% (but <100%) correct
# citations get a lighter "minor note" flag instead of "needs review". Same treatment as every
# other threshold in this project: a real, adjustable number, not a settled one.


def compute_verdict(per_citation_results):
    """Aggregation happens in code, not the model -- same principle as the ranking fix:
    don't trust a single holistic judgment call across multiple items, since a majority-
    correct signal can mask a minority-wrong one. Each citation gets an atomic, independent
    check; the overall verdict is a deterministic function of those atomic results.

    Four tiers, not a binary grounded/not: a 9/10-correct actionable and a 2/10-correct
    actionable were previously both just 'partially_grounded' -- identical treatment despite
    very different real risk. Splitting this preserves the difference instead of losing it."""
    supports = [r["supports_claim"] for r in per_citation_results]
    if not supports:
        return "not_grounded"  # edge case: no citations at all
    correct_pct = sum(supports) / len(supports)
    if correct_pct == 1.0:
        return "grounded"
    elif correct_pct == 0.0:
        return "not_grounded"
    elif correct_pct >= MINOR_NOTE_THRESHOLD:
        return "minor_note"
    else:
        return "needs_review"


def fetch_raw_text(conn, review_ids):
    placeholders = ",".join("?" for _ in review_ids)
    rows = conn.execute(
        f"SELECT review_id, raw_review FROM reviews WHERE review_id IN ({placeholders})", review_ids
    ).fetchall()
    return dict(rows)


def judge_actionable(actionable, raw_texts, chunk_size=5):
    """Judges citations in small sub-batches rather than all at once -- keeps every
    single citation genuinely verified (nothing skipped), while staying comfortably
    under the TPM ceiling regardless of how long any individual review's raw text
    happens to be. A large single request was the actual cause of real 413 failures
    (see design_evolution_log.md)."""
    review_ids = actionable["supporting_review_ids"]
    all_results = []
    technical_error = None

    for i in range(0, len(review_ids), chunk_size):
        chunk_ids = review_ids[i:i + chunk_size]
        if i > 0:
            time.sleep(2)  # small gap between sub-batches -- avoids bursting through a rolling TPM window
        excerpts = "\n".join(f"[{rid}]: {raw_texts.get(rid, '(review not found)')}" for rid in chunk_ids)
        user_content = (
            f"ACTIONABLE:\nTitle: {actionable['title']}\nDescription: {actionable['description']}\n\n"
            f"CITED REVIEW EXCERPTS:\n{excerpts}"
        )
        try:
            raw = tc.synthesize(JUDGE_PROMPT, user_content, model=JUDGE_MODEL, provider=JUDGE_PROVIDER, max_tokens=1000)
            chunk_results = json.loads(raw)
            if not isinstance(chunk_results, list):
                raise ValueError("expected a list")
            all_results.extend(chunk_results)
        except (json.JSONDecodeError, ValueError, RuntimeError) as e:
            technical_error = f"Judge failed on a sub-batch ({len(chunk_ids)} citations): {str(e)}"
            all_results.extend([{"review_id": rid, "supports_claim": False, "note": "(see technical error above)"} for rid in chunk_ids])

    return all_results, technical_error


def process_actionables(conn, actionables):
    results = []
    for idx, a in enumerate(actionables):
        if idx > 0:
            time.sleep(2)  # small gap between actionables -- same burstiness reasoning as between sub-batches
        raw_texts = fetch_raw_text(conn, a["supporting_review_ids"])
        per_citation, technical_error = judge_actionable(a, raw_texts)
        verdict = compute_verdict(per_citation)

        if verdict == "grounded":
            disposal = "shown_to_pm"
        elif verdict == "minor_note":
            disposal = "shown_to_pm_minor_note"  # visible but low-alarm -- one small flaw, PM can skim past
        elif verdict == "needs_review":
            disposal = "shown_to_pm_flagged"  # real signal preserved, PM makes the call
        else:  # not_grounded
            disposal = "hidden_from_pm_logged_internally"  # no real basis, but keep for the metric denominator

        results.append({
            **a,
            "verdict": verdict,
            "per_citation_results": per_citation,
            "technical_error": technical_error,
            "disposal": disposal,
            "cited_excerpts": raw_texts,
        })
    return results


def print_groundedness_summary(results):
    print(f"=== Groundedness results for {len(results)} actionables ===\n")
    grounded_count = sum(1 for r in results if r["verdict"] == "grounded")
    minor_note_count = sum(1 for r in results if r["verdict"] == "minor_note")
    needs_review_count = sum(1 for r in results if r["verdict"] == "needs_review")
    not_grounded_count = sum(1 for r in results if r["verdict"] == "not_grounded" and not r["technical_error"])
    technical_failures = [r for r in results if r["technical_error"]]
    valid_results = [r for r in results if not r["technical_error"]]
    total_citations = sum(len(r["per_citation_results"]) for r in valid_results)
    correct_citations = sum(sum(1 for c in r["per_citation_results"] if c["supports_claim"]) for r in valid_results)

    for r in results:
        print(f"[{r['verdict'].upper()}] {r['title']}")
        if r["technical_error"]:
            print(f"  TECHNICAL ERROR (not a real groundedness finding): {r['technical_error']}")
            print(f"  All {len(r['per_citation_results'])} citations defaulted to fail-safe reject due to this error.")
        else:
            failing = [c for c in r['per_citation_results'] if not c['supports_claim']]
            if failing:
                print(f"  {len(failing)}/{len(r['per_citation_results'])} citations do NOT support the claim:")
                for c in failing:
                    print(f"    - {c['review_id']}: {c['note']}")
            else:
                print(f"  All {len(r['per_citation_results'])} citations support the claim.")
        print(f"  Disposal: {r['disposal']}")
        print()

    if results:
        print(f"Actionable-level breakdown ({len(results)} total):")
        print(f"  Grounded (100% correct):        {grounded_count}")
        print(f"  Minor note (>={MINOR_NOTE_THRESHOLD:.0%} correct):     {minor_note_count}")
        print(f"  Needs review (<{MINOR_NOTE_THRESHOLD:.0%} correct):    {needs_review_count}")
        print(f"  Not grounded (0% correct):      {not_grounded_count}")
        if technical_failures:
            print(f"  Technical failure (unverified): {len(technical_failures)}")
        print(f"  -- disposal: grounded+minor_note both shown to PM (minor_note still names the flaw); needs_review shown but flagged; not_grounded hidden")
    if total_citations > 0:
        print(f"\nCitation-level accuracy (individual citations correct, technical failures excluded): {correct_citations}/{total_citations} = {correct_citations/total_citations:.1%}")
        print(f"  -- this is the more granular signal on underlying synthesis quality")
    elif results:
        print("Citation-level accuracy: no valid (non-technical-failure) results to compute this from.")


def save_groundedness_results(app_id, track, results):
    output_file = f"groundedness_results_{app_id}_{track}.json"
    with open(output_file, "w") as f:
        json.dump(results, f, indent=2)
    return output_file


def run_groundedness_check(app_id, track, actionables):
    """Callable entry point for the orchestrator -- same logic the CLI uses,
    just returning results instead of only printing them."""
    conn = sqlite3.connect(DB_PATH)
    results = process_actionables(conn, actionables)
    conn.close()
    return results


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app_id", required=True)
    parser.add_argument("--track", default="issues", help="issues, feature_requests, or working")
    parser.add_argument("--input_file", default=None, help="defaults to actionables_{app_id}_{track}.json")
    args = parser.parse_args()
    input_file = args.input_file or f"actionables_{args.app_id}_{args.track}.json"

    with open(input_file) as f:
        actionables = json.load(f)

    results = run_groundedness_check(args.app_id, args.track, actionables)
    print_groundedness_summary(results)
    output_file = save_groundedness_results(args.app_id, args.track, results)
    print(f"\nFull results saved to {output_file}")