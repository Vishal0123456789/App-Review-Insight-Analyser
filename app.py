"""
MILESTONE 2: full pipeline wired in -- real scraping, Task 1, Task 2, live
progress, results display, and dashboard. Rate limiter and app selection
carried over from Milestone 1, confirmed working.

Run locally: python3 -m streamlit run app.py
"""

import sqlite3
import json
import streamlit as st
import pandas as pd
import altair as alt
from datetime import date, timedelta
import rate_limiter
import pipeline_runner
import email_sender

DB_PATH = "reviews.db"

# Design system colors -- same palette as the theme, used deliberately (not
# default chart colors) so "bad/caution/good" always maps the same way
# across every chart: rust=concerning, amber=caution, sage=good.
C_RUST = "#B85C38"
C_AMBER = "#D4A24E"
C_SAGE = "#6B9080"

st.set_page_config(page_title="App Review Insight Analyser", page_icon="📊", layout="wide")

st.markdown("""
<style>
@import url('https://fonts.googleapis.com/css2?family=Fraunces:wght@600;700&family=IBM+Plex+Sans:wght@400;500;600&family=IBM+Plex+Mono:wght@400;500&display=swap');

h1, h2, h3 { font-family: 'Fraunces', serif !important; }
p, li, label, button, .stMarkdown, .stCaption { font-family: 'IBM Plex Sans', sans-serif !important; }
.mono { font-family: 'IBM Plex Mono', monospace !important; }

/* Tile styling -- scoped specifically to these keyed containers' buttons only,
   not a broad selector, to avoid the earlier icon-font regression. */
.st-key-issues_tile button {
    background-color: rgba(184, 92, 56, 0.15) !important;
    border: 1px solid rgba(184, 92, 56, 0.4) !important;
    border-left: 4px solid #B85C38 !important;
    height: 90px !important;
    font-size: 1.05rem !important;
}
.st-key-fr_tile button {
    background-color: rgba(212, 162, 78, 0.15) !important;
    border: 1px solid rgba(212, 162, 78, 0.4) !important;
    border-left: 4px solid #D4A24E !important;
    height: 90px !important;
    font-size: 1.05rem !important;
}
.st-key-working_tile button {
    background-color: rgba(107, 144, 128, 0.15) !important;
    border: 1px solid rgba(107, 144, 128, 0.4) !important;
    border-left: 4px solid #6B9080 !important;
    height: 90px !important;
    font-size: 1.05rem !important;
}

/* Dialog content background tinting -- styles the content container directly
   (same proven mechanism as the tiles above), rather than trying to reach the
   dialog's outer chrome via an unverified testid + :has() selector, which did
   not work. Note: this colors the content area only, not Streamlit's own
   title bar/close button chrome above it, which isn't reachable this way. */
.st-key-issues_dialog {
    background-color: rgba(184, 92, 56, 0.15) !important;
    border-radius: 8px !important;
    padding: 1.25rem !important;
}
.st-key-fr_dialog {
    background-color: rgba(212, 162, 78, 0.15) !important;
    border-radius: 8px !important;
    padding: 1.25rem !important;
}
.st-key-working_dialog {
    background-color: rgba(107, 144, 128, 0.15) !important;
    border-radius: 8px !important;
    padding: 1.25rem !important;
}
</style>
""", unsafe_allow_html=True)


def get_available_apps():
    conn = sqlite3.connect(DB_PATH)
    try:
        rows = conn.execute("SELECT app_id FROM app_registry ORDER BY app_id").fetchall()
    except sqlite3.OperationalError:
        rows = []
    conn.close()
    return [r[0] for r in rows]


def get_dashboard_stats(app_id, start_date, end_date):
    conn = sqlite3.connect(DB_PATH)
    total = conn.execute(
        "SELECT COUNT(*) FROM reviews WHERE app_id = ? AND date BETWEEN ? AND ?",
        (app_id, str(start_date), str(end_date)),
    ).fetchone()[0]
    avg_rating = conn.execute(
        "SELECT AVG(rating) FROM reviews WHERE app_id = ? AND date BETWEEN ? AND ? AND rating IS NOT NULL",
        (app_id, str(start_date), str(end_date)),
    ).fetchone()[0]
    platform_rows = conn.execute(
        "SELECT platform, COUNT(*) FROM reviews WHERE app_id = ? AND date BETWEEN ? AND ? GROUP BY platform",
        (app_id, str(start_date), str(end_date)),
    ).fetchall()
    rating_rows = conn.execute(
        "SELECT rating, COUNT(*) FROM reviews WHERE app_id = ? AND date BETWEEN ? AND ? AND rating IS NOT NULL GROUP BY rating ORDER BY rating",
        (app_id, str(start_date), str(end_date)),
    ).fetchall()
    sentiment_rows = conn.execute(
        "SELECT sentiment, COUNT(*) FROM reviews WHERE app_id = ? AND date BETWEEN ? AND ? AND sentiment IS NOT NULL GROUP BY sentiment",
        (app_id, str(start_date), str(end_date)),
    ).fetchall()
    category_rows = conn.execute(
        "SELECT category, COUNT(*) FROM reviews WHERE app_id = ? AND date BETWEEN ? AND ? "
        "AND category IS NOT NULL AND category NOT IN ('PARSE_FAILED', 'INVALID_CATEGORY') GROUP BY category",
        (app_id, str(start_date), str(end_date)),
    ).fetchall()
    conn.close()
    return total, avg_rating, dict(platform_rows), dict(rating_rows), dict(sentiment_rows), dict(category_rows)


def build_track_markdown(track_title, results):
    shown = [r for r in results if r["disposal"] in ("shown_to_pm", "shown_to_pm_minor_note", "shown_to_pm_flagged")]
    lines = [f"# {track_title}", ""]
    if not shown:
        lines.append("*No items this run.*")
    for r in shown:
        flag = (" [NEEDS REVIEW]" if r["disposal"] == "shown_to_pm_flagged"
                else " [minor note]" if r["disposal"] == "shown_to_pm_minor_note" else "")
        lines.append(f"## {r['title']}{flag}")
        lines.append(r["description"])
        lines.append(f"*Affected: ~{r.get('affected_count', '?')} reviews ({len(r['supporting_review_ids'])} cited)*")
        lines.append("")
    return "\n".join(lines)


def fetch_review_texts(review_ids):
    if not review_ids:
        return {}
    conn = sqlite3.connect(DB_PATH)
    placeholders = ",".join("?" for _ in review_ids)
    rows = conn.execute(f"SELECT review_id, raw_review FROM reviews WHERE review_id IN ({placeholders})", review_ids).fetchall()
    conn.close()
    return dict(rows)


def render_actionable(a):
    if a["disposal"] == "shown_to_pm_flagged":
        badge = " :red[**NEEDS REVIEW**]"
    elif a["disposal"] == "shown_to_pm_minor_note":
        badge = " :orange[*minor note*]"
    else:
        badge = ""
    st.markdown(f"**{a['title']}**{badge}")
    st.write(a["description"])
    st.caption(f"Affected: ~{a.get('affected_count', '?')} reviews ({len(a['supporting_review_ids'])} cited)")

    citations = a.get("per_citation_results", [])
    review_ids = [c["review_id"] for c in citations]
    texts = fetch_review_texts(review_ids)
    flagged_count = sum(1 for c in citations if not c["supports_claim"])
    label = f"{len(citations)} cited review(s)"
    if flagged_count:
        label += f" -- {flagged_count} flagged"
    label += " -- click to see full evidence"

    with st.expander(label):
        for c in citations:
            mark = ":green[✓]" if c["supports_claim"] else ":red[✗]"
            text = texts.get(c["review_id"], "(review text not found)")
            st.markdown(f"{mark} `{c['review_id']}`")
            st.caption(text)
            if not c["supports_claim"]:
                st.caption(f"*Why flagged: {c['note']}*")
            st.write("")
    st.divider()


def render_track(results, empty_message, technical_error=None, track_title="", app_id=""):
    if technical_error:
        st.error(f"Technical failure in this track (not a real finding -- the synthesis step itself broke): {technical_error}")
        return
    shown = [r for r in results if r["disposal"] in ("shown_to_pm", "shown_to_pm_minor_note", "shown_to_pm_flagged")]
    if not shown:
        st.info(empty_message)
        return

    col_a, col_b = st.columns(2)
    col_a.download_button(
        "Download as Markdown", build_track_markdown(track_title, results),
        file_name=f"{app_id}_{track_title.lower().replace(' ', '_')}.md", mime="text/markdown",
        key=f"dl_md_{track_title}",
    )
    col_b.download_button(
        "Download as JSON", json.dumps(shown, indent=2),
        file_name=f"{app_id}_{track_title.lower().replace(' ', '_')}.json", mime="application/json",
        key=f"dl_json_{track_title}",
    )
    st.write("")

    for a in shown:
        render_actionable(a)


def count_shown(results):
    return sum(1 for r in results if r["disposal"] in ("shown_to_pm", "shown_to_pm_minor_note", "shown_to_pm_flagged"))


def tile_label(icon, name, results, error):
    if error:
        return f"{icon} {name} — ⚠️ technical error"
    count = count_shown(results)
    return f"{icon} {name} — {count} item{'s' if count != 1 else ''}"


@st.dialog("🔴 Issues", width="large")
def show_issues_dialog():
    with st.container(key="issues_dialog"):
        r = st.session_state["results"]
        render_track(r["issues"], "No issues cleared groundedness verification this run.",
                      st.session_state["track_errors"].get("issues"), "Issues", st.session_state["results_app"])


@st.dialog("💡 Feature Requests", width="large")
def show_fr_dialog():
    with st.container(key="fr_dialog"):
        r = st.session_state["results"]
        render_track(r["feature_requests"],
                      "Feature request volume didn't clear the 5% threshold this run -- not enough people asking for the same thing to surface a theme.",
                      st.session_state["track_errors"].get("feature_requests"), "Feature Requests", st.session_state["results_app"])


@st.dialog("✅ What's Working", width="large")
def show_working_dialog():
    with st.container(key="working_dialog"):
        r = st.session_state["results"]
        render_track(r["working"], "No positive themes cleared groundedness verification this run.",
                      st.session_state["track_errors"].get("working"), "Working", st.session_state["results_app"])


st.title("App Review Insight Analyser")
st.caption("Synthesizes app store reviews into cited, groundedness-checked product insights.")

with st.sidebar:
    st.header("Run Analysis")

    apps = get_available_apps()
    if not apps:
        st.error("No apps found in app_registry. Check reviews.db is in this folder.")
        selected_app = None
    else:
        selected_app = st.selectbox("App", apps)

    col1, col2 = st.columns(2)
    with col1:
        min_start = date.today() - timedelta(days=180)
        max_start = date.today()

        def clamp_end_date():
            # Keeps end_date valid whenever start_date changes -- without this,
            # Streamlit errors if the previously-picked end_date falls outside
            # the newly start_date-derived range.
            s = st.session_state["start_date_input"]
            max_end = min(s + timedelta(days=45), date.today())
            if "end_date_input" not in st.session_state or st.session_state["end_date_input"] < s or st.session_state["end_date_input"] > max_end:
                st.session_state["end_date_input"] = max_end

        start_date = st.date_input(
            "From", value=date.today() - timedelta(days=30),
            min_value=min_start, max_value=max_start,
            key="start_date_input", on_change=clamp_end_date,
        )
    with col2:
        max_end = min(start_date + timedelta(days=45), date.today())
        # value= is ignored by Streamlit once "end_date_input" already exists in
        # session_state, so any correction must be written directly into
        # session_state before the widget is instantiated, not just passed as value=.
        if "end_date_input" not in st.session_state:
            st.session_state["end_date_input"] = max_end
        elif st.session_state["end_date_input"] < start_date or st.session_state["end_date_input"] > max_end:
            st.session_state["end_date_input"] = max_end

        end_date = st.date_input(
            "To", min_value=start_date, max_value=max_end,
            key="end_date_input",
            help="Date window is capped at 45 days from the start date.",
        )

    st.divider()

    allowed, used, remaining, reset_info = rate_limiter.check_rate_limit()
    st.markdown(f"**Runs today:** <span class='mono'>{used}/{rate_limiter.RUNS_PER_WINDOW}</span>", unsafe_allow_html=True)

    if allowed:
        st.success(f"{remaining} run(s) remaining in this 24h window")
        run_clicked = st.button("Run Analysis", type="primary", use_container_width=True)
    else:
        st.error(f"Daily limit reached. {reset_info}")
        run_clicked = False
        st.button("Run Analysis", disabled=True, use_container_width=True)

if run_clicked and selected_app:
    rate_limiter.log_run(selected_app)

    with st.status("Running analysis...", expanded=True) as status:
        st.write("This can take a few minutes -- scraping reviews, then running two "
                 "stages of AI analysis. Progress will update below as each stage completes.")

        def progress(msg):
            st.write(msg)

        try:
            results, track_errors = pipeline_runner.run_full_pipeline(selected_app, start_date, end_date, progress_callback=progress)
            st.session_state["results"] = results
            st.session_state["track_errors"] = track_errors
            st.session_state["results_app"] = selected_app
            st.session_state["results_range"] = (start_date, end_date)
            status.update(label="Analysis complete!", state="complete", expanded=False)
        except pipeline_runner.PipelineError as e:
            status.update(label="Analysis failed", state="error")
            st.error(str(e))

if "results" in st.session_state:
    app_id = st.session_state["results_app"]
    range_start, range_end = st.session_state["results_range"]
    results = st.session_state["results"]
    track_errors = st.session_state.get("track_errors", {})

    st.header(f"Dashboard — {app_id}")
    total, avg_rating, platforms, ratings, sentiments, categories = get_dashboard_stats(app_id, range_start, range_end)

    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Reviews fetched", total)
    col2.metric("Google Play", platforms.get("GooglePlay", 0))
    col3.metric("App Store", platforms.get("AppStore", 0))
    if avg_rating is not None:
        col4.metric("Avg. rating (this sample)", f"{avg_rating:.1f} ⭐")
    st.caption("Avg. rating reflects only the reviews fetched for this date range -- not the app's overall store rating.")

    st.write("")
    st.subheader("Analysis Results")
    st.caption("Click a tile to see full details, citations, and downloads for that section.")

    tile_col1, tile_col2, tile_col3 = st.columns(3)

    with tile_col1:
        with st.container(key="issues_tile"):
            if st.button(tile_label("🔴", "Issues", results["issues"], track_errors.get("issues")), use_container_width=True, key="issues_btn"):
                show_issues_dialog()

    with tile_col2:
        with st.container(key="fr_tile"):
            if st.button(tile_label("💡", "Feature Requests", results["feature_requests"], track_errors.get("feature_requests")), use_container_width=True, key="fr_btn"):
                show_fr_dialog()

    with tile_col3:
        with st.container(key="working_tile"):
            if st.button(tile_label("✅", "What's Working", results["working"], track_errors.get("working")), use_container_width=True, key="working_btn"):
                show_working_dialog()

    st.write("")
    email_col, button_col = st.columns([3, 1])
    with email_col:
        recipient_email = st.text_input("Email this report to:", key="report_email", label_visibility="collapsed", placeholder="Email this report to:")
    with button_col:
        send_clicked = st.button("Send Report", use_container_width=True, key="send_report_btn")

    if send_clicked:
        if not recipient_email:
            st.warning("Enter an email address first.")
        else:
            with st.spinner("Sending..."):
                html_content = email_sender.build_html_report(
                    app_id, range_start, range_end, total, avg_rating, platforms,
                    ratings, sentiments, results, track_errors,
                )
                success, error = email_sender.send_report_email(recipient_email, app_id, range_start, range_end, html_content)
            if success:
                st.success(f"Report sent to {recipient_email}.")
            else:
                st.error(f"Couldn't send email: {error}")

    st.divider()
    chart_col1, chart_col2 = st.columns(2)

    with chart_col1:
        if ratings:
            st.subheader("Review distribution by rating")
            rating_df = pd.DataFrame({"rating": [str(k) for k in ratings.keys()], "count": list(ratings.values())})
            pie = alt.Chart(rating_df).mark_arc(innerRadius=45).encode(
                theta=alt.Theta("count:Q"),
                color=alt.Color("rating:N", title="Stars",
                                 scale=alt.Scale(domain=["1", "2", "3", "4", "5"],
                                                  range=[C_RUST, "#C97A4A", C_AMBER, "#8FA888", C_SAGE])),
                tooltip=[alt.Tooltip("rating:N", title="Rating"), alt.Tooltip("count:Q", title="Reviews")],
            ).properties(width=280, height=280)
            st.altair_chart(pie, use_container_width=False)

    with chart_col2:
        if sentiments:
            st.subheader("Sentiment breakdown")
            sent_df = pd.DataFrame({"sentiment": list(sentiments.keys()), "count": list(sentiments.values())})
            bar = alt.Chart(sent_df).mark_bar().encode(
                x=alt.X("sentiment:N", title=None, sort=["Positive", "Neutral", "Negative"]),
                y=alt.Y("count:Q", title="Reviews"),
                color=alt.Color("sentiment:N", legend=None,
                                 scale=alt.Scale(domain=["Positive", "Neutral", "Negative"],
                                                  range=[C_SAGE, C_AMBER, C_RUST])),
                tooltip=[alt.Tooltip("sentiment:N"), alt.Tooltip("count:Q", title="Reviews")],
            ).properties(width=280, height=280)
            st.altair_chart(bar, use_container_width=False)

    st.write("")
    if categories:
        st.subheader("Reviews by category")
        cat_total = sum(categories.values())
        cat_df = pd.DataFrame({"category": list(categories.keys()), "count": list(categories.values())})
        cat_df["pct"] = cat_df["count"] / cat_total * 100
        cat_chart = alt.Chart(cat_df).mark_bar(color=C_AMBER).encode(
            x=alt.X("pct:Q", title="% of reviews"),
            y=alt.Y("category:N", sort="-x", title=None),
            tooltip=[alt.Tooltip("category:N"), alt.Tooltip("pct:Q", format=".1f", title="%"), alt.Tooltip("count:Q", title="Reviews")],
        ).properties(height=alt.Step(26))
        st.altair_chart(cat_chart, use_container_width=True)
else:
    st.info("Select an app and date range, then click **Run Analysis** in the sidebar to begin.")