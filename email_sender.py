"""
Sends the current run's report via Gmail SMTP, using an App Password (not the
regular account password -- requires 2-Step Verification enabled and an App
Password generated at myaccount.google.com/apppasswords).

Requires GMAIL_SENDER_EMAIL and GMAIL_APP_PASSWORD in .env.

Email design notes:
- Light background, not the app's dark theme -- dark HTML emails have real
  reliability problems (many clients override/ignore dark backgrounds while
  keeping specified text colors, risking invisible text). Brand colors
  (rust/amber/sage) are kept for accents, just not as the page background.
- Charts are built as HTML/CSS bars (proportional-width colored table cells),
  not embedded images -- more reliable for email specifically, since many
  clients block images by default until manually enabled, while HTML/CSS
  renders immediately every time.
- Inline styles throughout, not a <style> block -- many email clients strip
  <style> blocks or external font imports; inline styles are the most
  portable approach across clients (especially Outlook's limited renderer).
"""

import os
import re
import smtplib
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
from dotenv import load_dotenv

load_dotenv()

GMAIL_SENDER = os.environ.get("GMAIL_SENDER_EMAIL")
GMAIL_APP_PASSWORD = (os.environ.get("GMAIL_APP_PASSWORD") or "").replace(" ", "").strip() or None

C_RUST = "#B85C38"
C_AMBER = "#D4A24E"
C_SAGE = "#6B9080"
FONT_SERIF = "Georgia, 'Times New Roman', serif"
FONT_SANS = "Arial, Helvetica, sans-serif"


def is_valid_email(email):
    return re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", email or "") is not None


def _bar_row(label, count, pct, color):
    return f"""
    <tr>
      <td style="padding:4px 10px 4px 0; font-family:{FONT_SANS}; font-size:13px; color:#333; white-space:nowrap;">{label}</td>
      <td style="padding:4px 0; width:100%;">
        <table cellpadding="0" cellspacing="0" style="width:100%; background-color:#eee; border-radius:4px;">
          <tr><td style="width:{max(pct, 2):.0f}%; background-color:{color}; border-radius:4px; height:14px; font-size:1px;">&nbsp;</td>
              <td style="font-size:1px;">&nbsp;</td></tr>
        </table>
      </td>
      <td style="padding:4px 0 4px 10px; font-family:{FONT_SANS}; font-size:13px; color:#666; white-space:nowrap;">{count}</td>
    </tr>"""


def _build_chart_html(title, data_dict, color_map, default_color):
    if not data_dict:
        return ""
    total = sum(data_dict.values())
    rows = "".join(
        _bar_row(str(k), v, (v / total * 100) if total else 0, color_map.get(str(k), default_color))
        for k, v in data_dict.items()
    )
    return f"""
    <h3 style="font-family:{FONT_SERIF}; color:#222; margin:24px 0 10px;">{title}</h3>
    <table cellpadding="0" cellspacing="0" style="width:100%; max-width:500px;">{rows}</table>"""


def _build_dashboard_html(total, avg_rating, platforms):
    avg_rating_html = f"{avg_rating:.1f} ⭐" if avg_rating is not None else "N/A"
    metrics = [
        ("Reviews fetched", total),
        ("Google Play", platforms.get("GooglePlay", 0)),
        ("App Store", platforms.get("AppStore", 0)),
        ("Avg. rating (this sample)", avg_rating_html),
    ]
    cells = "".join(f"""
        <td style="padding:14px; text-align:center; background-color:#f7f5f0; border-radius:8px;">
          <div style="font-family:{FONT_SANS}; font-size:12px; color:#777;">{label}</div>
          <div style="font-family:{FONT_SERIF}; font-size:22px; color:#222; margin-top:4px;">{value}</div>
        </td>
        <td style="width:10px;"></td>""" for label, value in metrics)
    return f"""
    <table cellpadding="0" cellspacing="0" style="width:100%; margin-bottom:8px;"><tr>{cells}</tr></table>
    <p style="font-family:{FONT_SANS}; font-size:11px; color:#999; margin:6px 0 0;">Avg. rating reflects only the reviews fetched for this date range -- not the app's overall store rating.</p>"""


def _build_section_html(icon, title, color, actionables, empty_message, technical_error):
    header = f"""<h2 style="font-family:{FONT_SERIF}; color:{color}; border-bottom:2px solid {color}; padding-bottom:6px; margin:32px 0 14px;">{icon} {title}</h2>"""

    if technical_error:
        return header + f"""<p style="font-family:{FONT_SANS}; color:#a33; background-color:#fdf0ee; padding:10px; border-radius:6px;">Technical failure in this track (not a real finding): {technical_error}</p>"""

    shown = [a for a in actionables if a["disposal"] in ("shown_to_pm", "shown_to_pm_minor_note", "shown_to_pm_flagged")]
    if not shown:
        return header + f"""<p style="font-family:{FONT_SANS}; color:#777; font-style:italic;">{empty_message}</p>"""

    items = ""
    for a in shown:
        badge = ""
        if a["disposal"] == "shown_to_pm_flagged":
            badge = """ <span style="color:#a33; font-size:12px; font-weight:bold;">NEEDS REVIEW</span>"""
        elif a["disposal"] == "shown_to_pm_minor_note":
            badge = f""" <span style="color:{C_AMBER}; font-size:12px; font-style:italic;">minor note</span>"""
        items += f"""
        <div style="background-color:#fafafa; border-left:4px solid {color}; padding:12px 16px; margin-bottom:12px; border-radius:0 6px 6px 0;">
          <div style="font-family:{FONT_SANS}; font-weight:bold; font-size:15px; color:#222;">{a['title']}{badge}</div>
          <div style="font-family:{FONT_SANS}; font-size:13px; color:#444; margin-top:4px;">{a['description']}</div>
          <div style="font-family:{FONT_SANS}; font-size:12px; color:#888; margin-top:6px;">Affected: ~{a.get('affected_count', '?')} reviews ({len(a['supporting_review_ids'])} cited)</div>
        </div>"""
    return header + items


def build_html_report(app_id, start_date, end_date, total, avg_rating, platforms, ratings, sentiments, results, track_errors):
    rating_colors = {"1": C_RUST, "2": "#C97A4A", "3": C_AMBER, "4": "#8FA888", "5": C_SAGE}
    sentiment_colors = {"Positive": C_SAGE, "Neutral": C_AMBER, "Negative": C_RUST}

    body = f"""
    <div style="max-width:640px; margin:0 auto; padding:24px; background-color:#ffffff;">
      <h1 style="font-family:{FONT_SERIF}; color:#222; margin-bottom:2px;">App Review Insights: {app_id}</h1>
      <p style="font-family:{FONT_SANS}; font-size:13px; color:#777; margin-top:0;">{start_date} to {end_date}</p>

      {_build_dashboard_html(total, avg_rating, platforms)}
      {_build_chart_html("Review distribution by rating", ratings, rating_colors, C_AMBER)}
      {_build_chart_html("Sentiment breakdown", sentiments, sentiment_colors, C_AMBER)}

      {_build_section_html("🔴", "Issues", C_RUST, results["issues"], "No issues cleared groundedness verification this run.", track_errors.get("issues"))}
      {_build_section_html("💡", "Feature Requests", C_AMBER, results["feature_requests"], "Feature request volume didn't clear the 5% threshold this run.", track_errors.get("feature_requests"))}
      {_build_section_html("✅", "What's Working", C_SAGE, results["working"], "No positive themes cleared groundedness verification this run.", track_errors.get("working"))}

      <p style="font-family:{FONT_SANS}; font-size:11px; color:#aaa; margin-top:32px; border-top:1px solid #eee; padding-top:12px;">Generated by App Review Insight Analyser.</p>
    </div>"""
    return body


def send_report_email(recipient, app_id, start_date, end_date, html_content):
    """Returns (success: bool, error_message: str or None)."""
    if not GMAIL_SENDER or not GMAIL_APP_PASSWORD:
        return False, "Email not configured -- missing GMAIL_SENDER_EMAIL or GMAIL_APP_PASSWORD in .env"
    if not is_valid_email(recipient):
        return False, f"'{recipient}' doesn't look like a valid email address"

    msg = MIMEMultipart("alternative")
    msg["From"] = GMAIL_SENDER
    msg["To"] = recipient
    msg["Subject"] = f"App Review Insights: {app_id} ({start_date} to {end_date})"
    msg.attach(MIMEText(html_content, "html"))

    try:
        with smtplib.SMTP("smtp.gmail.com", 587) as server:
            server.starttls()
            server.login(GMAIL_SENDER, GMAIL_APP_PASSWORD)
            server.send_message(msg)
        return True, None
    except smtplib.SMTPAuthenticationError:
        return False, "Gmail rejected the login -- check GMAIL_APP_PASSWORD is a real App Password, not your regular Gmail password"
    except Exception as e:
        return False, str(e)