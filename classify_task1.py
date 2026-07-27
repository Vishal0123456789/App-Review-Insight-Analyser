"""
Day 3 build (v2): batched Task 1 classification with automatic, inline,
per-app category taxonomy bootstrap on first run for a given app.

Run: pip install groq langdetect python-dotenv
Run migrate_db.py once before this, if not already done.
"""

import os
import sqlite3
import json
import argparse
import re
from dotenv import load_dotenv
from openai import OpenAI, RateLimitError, APIStatusError
from langdetect import detect, LangDetectException

load_dotenv()

DB_PATH = "reviews.db"
BATCH_SIZE = 10
MODEL = "llama-3.3-70b-versatile"
CURRENT_PROVIDER = "groq"  # "groq" or "gemini" -- change alongside MODEL when swapping

# Same multi-key fallback pattern as task2_common.py -- parallel implementation, not a
# shared import, since importing a module named "task2_common" into a Task 1 file would
# be confusing naming even though the underlying logic is generic. Set GROQ_API_KEY_2 /
# GEMINI_API_KEY_2 in .env for automatic, operator-side fallback (see design_evolution_log.md).
PROVIDER_CONFIG = {
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "keys": [k for k in [os.environ.get("GROQ_API_KEY"), os.environ.get("GROQ_API_KEY_2")] if k],
    },
    "gemini": {
        "base_url": "https://generativelanguage.googleapis.com/v1beta/openai/",
        "keys": [k for k in [os.environ.get("GEMINI_API_KEY"), os.environ.get("GEMINI_API_KEY_2")] if k],
    },
}

UNIVERSAL_CATEGORIES = [
    "Payment", "Login", "App stability", "UI", "UX",
    "Pricing", "Feature request", "Bug",
    "Customer support", "Notifications/communication",
]
ALWAYS_PRESENT = ["Other"]

BOOTSTRAP_PROMPT = """You are looking at a sample of real app store reviews for a specific app.
The system already has these UNIVERSAL topic categories that apply to any app:
{universal}

Your job: identify AT MOST 2 additional topic categories that are specific to THIS app's domain
and clearly NOT covered by the universal list -- based only on real, recurring patterns
you actually see in the sample below. Categories are neutral TOPICS (what the review is about),
not judgments -- do not name a category as if it implies a problem (e.g. use "Order execution",
not "Order execution issue"), since reviews on any topic can be positive or negative.
Do not invent categories with no real support in the sample. If you find zero genuinely new
topics, return an empty list.

Reviews sample:
{sample}

Output ONLY a JSON array of category name strings (0, 1, or 2 items), nothing else.
Example: ["Order execution"]
"""

CLASSIFY_PROMPT_TEMPLATE = """You classify a BATCH of app store reviews. Return a JSON array, one object per review, in the SAME ORDER as given, each keyed to its review_id.

For each review, determine:
CATEGORY (pick exactly one, closed list): {categories}
  - You MUST return one of the exact strings above, character-for-character. Never invent a new category name, a variant, or a synonym.
  - Category = the TOPIC the review is about, based on root cause -- NOT a judgment of whether it's a problem. A review can be POSITIVE about a topic (e.g. "great customer support!" is category "Customer support", NOT a sign anything is wrong).
  - Category is fully independent of sentiment and severity. Do not let the category name bias you toward assuming something is wrong -- a review praising a topic and a review complaining about the same topic get the SAME category, different sentiment/severity.
  - "Payment" = money movement: deposits, withdrawals, fund transfers, adding funds (positive or negative).
  - "App stability" is a LAST-RESORT broad category for genuinely undifferentiated, whole-app complaints only (e.g. "app won't open at all", generic slowness with no named cause). If a more specific category applies -- Bug, Login, Payment, or an app-specific extension category -- ALWAYS use the specific one instead, even if the review also sounds like a general complaint.
  - "Other" = the review doesn't clearly fit any topic above (this includes both vague praise with nothing specific, and vague complaints with nothing specific).
  - CRITICAL: a short, enthusiastic, topic-less review ("good", "nice", "awesome", "very good app") MUST be "Other", never a specific category. Do not let positive tone pull you toward picking a plausible-sounding category (e.g. UI, UX) when the review names no actual feature, screen, or function. Only assign a specific category when the review names something concrete that maps to it.

SEVERITY (independent of category AND sentiment, pick exactly one): High / Medium / Low
  - High: blocks a core task (payment, login, app launch, trade execution), data loss, security/fraud, OR a major feature broken even if a workaround exists.
  - Medium: friction, annoyance, performance issue, doesn't block the task
  - Low: cosmetic, trivial annoyance, or no real issue at all (e.g. pure praise).
  - For feature requests specifically, use this test: does the review describe a CURRENT, RECURRING cost or friction in using something the app ALREADY does (e.g. "I have to manually redo this every single time because there's no default setting" -- describes existing, repeated friction with an existing feature, can be Medium or High) -- or does it ask for an entirely NEW capability/market the app doesn't offer at all (e.g. "please add USA stock investing" -- nothing existing is broken or costly, it's a wish for expanded scope, stays Low or Medium regardless of how enthusiastically or politely it's asked)? Do not rate a request High just because it sounds important or many users might want it -- severity here is about whether something TODAY is costly to use, not about how desirable the request is.
  - Base severity ONLY on what the review describes happening to the user. Do not derive severity from sentiment (a positive review can still describe a real issue) and do not speculate about business consequences (churn, revenue) the review doesn't state.

SENTIMENT: Positive, Negative, or Neutral

SHORT_SUMMARY: up to 10 words, plain restatement of the core point, no embellishment.

Output ONLY a JSON array, exactly this shape, no other text:
[{{"review_id": "...", "category": "...", "severity": "...", "sentiment": "...", "short_summary": "..."}}, ...]
"""


def get_or_create_category_list(conn, app_id):
    row = conn.execute("SELECT category_list FROM app_categories WHERE app_id = ?", (app_id,)).fetchone()
    if row:
        print(f"Category list already locked for {app_id}, using existing.")
        return json.loads(row[0])

    print(f"No category list found for {app_id} -- running one-time bootstrap...")
    sample = conn.execute(
        "SELECT raw_review FROM reviews WHERE app_id = ? ORDER BY RANDOM() LIMIT 60", (app_id,)
    ).fetchall()
    sample_text = "\n".join(f"- {r[0]}" for r in sample if r[0])

    prompt = BOOTSTRAP_PROMPT.format(universal=", ".join(UNIVERSAL_CATEGORIES), sample=sample_text)
    raw_output = call_with_fallback([{"role": "user", "content": prompt}])
    try:
        extensions = json.loads(raw_output)
        if not isinstance(extensions, list):
            extensions = []
    except json.JSONDecodeError:
        print("  Bootstrap call returned unparseable output, defaulting to zero extensions.")
        extensions = []

    extensions = extensions[:2]  # hard cap, matches the design (0-2, not forced)
    full_list = UNIVERSAL_CATEGORIES + extensions + ALWAYS_PRESENT

    conn.execute(
        "INSERT INTO app_categories (app_id, category_list, extension_categories) VALUES (?, ?, ?)",
        (app_id, json.dumps(full_list), json.dumps(extensions)),
    )
    conn.commit()
    print(f"  Locked category list for {app_id}: extensions found = {extensions}")
    return full_list


def extract_json(text):
    """Extract a JSON array/object from text that may have prose before/after
    and/or markdown fences anywhere -- more robust than only stripping fences
    at the exact start/end, which fails when a model adds explanatory prose
    before the fence (a real case hit testing gemini-3.5-flash for Task 2)."""
    text = text.strip()
    text = re.sub(r"```[a-zA-Z]*\n?", "", text)
    text = text.replace("```", "")
    start_bracket = text.find("[")
    start_brace = text.find("{")
    candidates = [i for i in (start_bracket, start_brace) if i != -1]
    if not candidates:
        return text
    start = min(candidates)
    end_char = "]" if start == start_bracket else "}"
    end = text.rfind(end_char)
    if end == -1 or end < start:
        return text[start:].strip()
    return text[start:end + 1].strip()


def call_with_fallback(messages, model=None):
    """Try each configured key for the current provider in turn on rate-limit or
    request-too-large errors, before giving up. Returns raw text, JSON-extracted."""
    config = PROVIDER_CONFIG[CURRENT_PROVIDER]
    keys = config["keys"]
    if not keys:
        raise RuntimeError(f"No API keys configured for provider '{CURRENT_PROVIDER}' -- check .env")

    last_error = None
    for i, key in enumerate(keys):
        client = OpenAI(api_key=key, base_url=config["base_url"])
        try:
            response = client.chat.completions.create(
                model=model or MODEL,
                messages=messages,
                temperature=0,
                max_tokens=8000,  # matches task2_common.py's value -- a higher ceiling is always safe (the model stops when done, doesn't fill the budget), only a too-low one causes truncation
            )
            if i > 0:
                print(f"  (succeeded on fallback key {i + 1}/{len(keys)})")
            return extract_json(response.choices[0].message.content)
        except RateLimitError as e:
            print(f"  Key {i + 1}/{len(keys)} hit a rate limit. {'Trying next key...' if i + 1 < len(keys) else 'No more keys to try.'}")
            last_error = e
        except APIStatusError as e:
            if e.status_code == 413:
                print(f"  Key {i + 1}/{len(keys)} hit request-too-large (413) -- switching keys may not help "
                      f"here, since this is a per-request ceiling, not an exhausted-quota issue.")
                last_error = e
            else:
                raise

    raise RuntimeError(f"All {len(keys)} key(s) for '{CURRENT_PROVIDER}' failed. Last error: {last_error}")


def detect_language(text):
    try:
        return detect(text)
    except LangDetectException:
        return "unknown"


def fill_languages(conn, app_id):
    rows = conn.execute(
        "SELECT review_id, raw_review FROM reviews WHERE app_id = ? AND language IS NULL", (app_id,)
    ).fetchall()
    for review_id, text in rows:
        conn.execute("UPDATE reviews SET language = ? WHERE review_id = ?", (detect_language(text or ""), review_id))
    conn.commit()
    print(f"Language detection filled for {len(rows)} reviews.")


def get_unclassified_batch(conn, app_id, limit):
    return conn.execute(
        "SELECT review_id, raw_review FROM reviews WHERE app_id = ? AND category IS NULL LIMIT ?",
        (app_id, limit),
    ).fetchall()


def classify_batch(batch, category_list):
    user_content = "\n\n".join(f"review_id: {rid}\nreview: {text}" for rid, text in batch)
    system_prompt = CLASSIFY_PROMPT_TEMPLATE.format(categories=", ".join(category_list))
    return call_with_fallback([
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_content},
    ])


def store_results(conn, results, expected_ids, valid_categories):
    returned_ids = set()
    for r in results:
        rid = r.get("review_id")
        if rid not in expected_ids:
            print(f"  WARNING: unexpected review_id {rid}, skipping.")
            continue
        severity = r.get("severity")
        category = r.get("category")
        if category not in valid_categories:
            print(f"  WARNING: invalid category '{category}' for {rid} (not in locked list) -- flagging for reclassification, not storing.")
            conn.execute("UPDATE reviews SET category = 'INVALID_CATEGORY' WHERE review_id = ?", (rid,))
            returned_ids.add(rid)  # still counts as "handled" so batch loop doesn't retry forever
            continue
        override_flag = 1 if severity == "High" else 0
        conn.execute("""
            UPDATE reviews SET category = ?, severity = ?, sentiment = ?, short_summary = ?, severity_override_flag = ?
            WHERE review_id = ?
        """, (category, severity, r.get("sentiment"), r.get("short_summary"), override_flag, rid))
        returned_ids.add(rid)
    conn.commit()
    return len(returned_ids), expected_ids - returned_ids


def run_classification(app_id, progress_callback=None):
    """Callable entry point -- returns (processed_count, failed_batches).
    progress_callback(message) is called with status updates if provided,
    so a UI (like the Streamlit pipeline) can show live progress."""
    def notify(msg):
        print(msg)
        if progress_callback:
            progress_callback(msg)

    conn = sqlite3.connect(DB_PATH)

    category_list = get_or_create_category_list(conn, app_id)
    fill_languages(conn, app_id)

    total = conn.execute(
        "SELECT COUNT(*) FROM reviews WHERE app_id = ? AND category IS NULL", (app_id,)
    ).fetchone()[0]
    notify(f"{total} unclassified reviews for {app_id}. Processing in batches of {BATCH_SIZE}...")

    processed, failed_batches = 0, 0
    while True:
        batch = get_unclassified_batch(conn, app_id, BATCH_SIZE)
        if not batch:
            break
        expected_ids = {rid for rid, _ in batch}

        raw_output = classify_batch(batch, category_list)
        try:
            results = json.loads(raw_output)
        except json.JSONDecodeError:
            failed_batches += 1
            for rid, _ in batch:
                conn.execute("UPDATE reviews SET category = 'PARSE_FAILED' WHERE review_id = ?", (rid,))
            conn.commit()
            continue

        ok, missing = store_results(conn, results, expected_ids, category_list)
        processed += ok
        notify(f"Classified {processed}/{total} reviews so far...")

    notify(f"Done classifying. {processed} classified, {failed_batches} batches failed to parse.")
    conn.close()
    return processed, failed_batches


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--app_id", required=True)
    args = parser.parse_args()
    run_classification(args.app_id)