"""
Shared helpers for Task 2 synthesis scripts (Issues, Feature Requests, What's Working).
Keeping this in one place means a fix here (e.g. the citation cap, JSON parsing) applies
to all three tracks at once, not three separate copies to keep in sync.
"""

import os
import json
import re
from dotenv import load_dotenv
from openai import OpenAI, RateLimitError, APIStatusError

load_dotenv()

DB_PATH = "reviews.db"
MODEL = "gemini-3.5-flash"  # LOCKED (Day 10) -- final choice for Task 2 synthesis, all three tracks
MAX_CITATIONS_PER_ACTIONABLE = 10  # see design_evolution_log.md Section 18 -- prevents judge truncation

# Provider config: base_url + a LIST of keys to fall back across on rate-limit/too-large
# errors. Set env vars like GEMINI_API_KEY, GEMINI_API_KEY_2, GROQ_API_KEY, GROQ_API_KEY_2.
# This is automatic, operator-side redundancy -- not the same as requiring an end-user to
# juggle accounts (see design_evolution_log.md for the distinction).
CURRENT_PROVIDER = "gemini"  # "gemini" or "groq" -- change alongside MODEL when swapping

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


def extract_json(text):
    """Extract a JSON array/object from text that may have prose before/after
    and/or markdown fences anywhere -- more robust than only stripping fences
    at the exact start/end, which fails when a model adds explanatory prose
    before the fence (a real case hit with gemini-3.5-flash on Track 1)."""
    text = text.strip()
    text = re.sub(r"```[a-zA-Z]*\n?", "", text)  # strip fence markers wherever they occur
    text = text.replace("```", "")

    start_bracket = text.find("[")
    start_brace = text.find("{")
    candidates = [i for i in (start_bracket, start_brace) if i != -1]
    if not candidates:
        return text  # no JSON structure found -- let json.loads fail naturally with a clear error
    start = min(candidates)
    end_char = "]" if start == start_bracket else "}"
    end = text.rfind(end_char)
    if end == -1 or end < start:
        return text[start:].strip()
    return text[start:end + 1].strip()


def fetch_review_text(conn, review_ids, mode="summary"):
    if not review_ids:
        return []
    placeholders = ",".join("?" for _ in review_ids)
    field = "short_summary" if mode == "summary" else "raw_review"
    return conn.execute(
        f"SELECT review_id, category, severity, sentiment, {field} FROM reviews WHERE review_id IN ({placeholders})",
        review_ids,
    ).fetchall()


def build_pool_text(rows, include_sentiment=False):
    lines = []
    for row in rows:
        review_id, category, severity, sentiment, text = row
        if include_sentiment:
            lines.append(f"review_id: {review_id} | category: {category} | severity: {severity} | sentiment: {sentiment} | text: {text}")
        else:
            lines.append(f"review_id: {review_id} | category: {category} | severity: {severity} | text: {text}")
    return "\n".join(lines)


def synthesize(system_prompt, pool_text, model=None, provider=None, max_tokens=8000, temperature=0):
    provider = provider or CURRENT_PROVIDER
    config = PROVIDER_CONFIG[provider]
    keys = config["keys"]
    if not keys:
        raise RuntimeError(f"No API keys configured for provider '{provider}' -- check .env")

    last_error = None
    for i, key in enumerate(keys):
        client = OpenAI(api_key=key, base_url=config["base_url"])
        try:
            response = client.chat.completions.create(
                model=model or MODEL,
                messages=[
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": pool_text},
                ],
                temperature=temperature,
                max_tokens=max_tokens,  # caller-specified -- synthesis needs more headroom than judging
            )
            if i > 0:
                print(f"  (succeeded on fallback key {i + 1}/{len(keys)})")
            return extract_json(response.choices[0].message.content)
        except RateLimitError as e:
            print(f"  Key {i + 1}/{len(keys)} hit a rate limit. {'Trying next key...' if i + 1 < len(keys) else 'No more keys to try.'}")
            last_error = e
        except APIStatusError as e:
            if e.status_code == 413:
                print(f"  Key {i + 1}/{len(keys)} hit a request-too-large error (413). Note: this often means "
                      f"EVERY key on this tier will hit the same wall, since it's a per-request ceiling, not "
                      f"an exhausted-quota issue -- switching keys may not actually help here.")
                last_error = e
            else:
                raise  # don't blindly retry unrelated errors (auth, bad request, etc.)

    raise RuntimeError(f"All {len(keys)} key(s) for '{provider}' failed. Last error: {last_error}")


def validate_citations(actionables, valid_review_ids):
    """Check that every cited review_id actually EXISTS in the pool sent to the model.
    This is a different, prerequisite check from groundedness -- groundedness verifies
    whether a real citation's CONTENT supports the claim; this verifies the citation is
    even a real review_id at all. A model can produce a plausible-looking ID (e.g. via a
    transcription error while reproducing a real one) that doesn't exist in the database --
    citation structure alone doesn't guarantee existence."""
    valid_set = set(valid_review_ids)
    for a in actionables:
        original = a.get("supporting_review_ids", [])
        real_ids = [rid for rid in original if rid in valid_set]
        fake_ids = [rid for rid in original if rid not in valid_set]
        if fake_ids:
            print(f"  WARNING: '{a.get('title')}' cited {len(fake_ids)} non-existent review_id(s), removed: {fake_ids}")
        a["supporting_review_ids"] = real_ids
        a["fabricated_citations_removed"] = fake_ids  # kept as a record, not silently dropped
    return actionables


def save_actionables(app_id, track_name, actionables):
    output_file = f"actionables_{app_id}_{track_name}.json"
    with open(output_file, "w") as f:
        json.dump(actionables, f, indent=2)
    return output_file


def lookup_severity_sentiment(conn, review_ids):
    """Look up ACTUAL stored severity/sentiment for a list of review_ids from the DB --
    used to compute aggregate ranking keys deterministically, rather than trusting the
    model to self-report metadata that's already ground truth in the database."""
    if not review_ids:
        return {}
    placeholders = ",".join("?" for _ in review_ids)
    rows = conn.execute(
        f"SELECT review_id, severity, sentiment FROM reviews WHERE review_id IN ({placeholders})", review_ids
    ).fetchall()
    return {rid: {"severity": sev, "sentiment": sent} for rid, sev, sent in rows}