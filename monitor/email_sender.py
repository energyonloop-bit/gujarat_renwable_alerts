"""Gmail SMTP notification sender for regulatory alerts, daily digests, and health checks."""

from __future__ import annotations

import html
import logging
import os
import smtplib
from email.message import EmailMessage
from typing import Any

logger = logging.getLogger(__name__)

SMTP_HOST = "smtp.gmail.com"
SMTP_PORT_SSL = 465


def _get_email_config() -> tuple[str, str, list[str]] | None:
    """Read Gmail SMTP credentials from environment variables."""
    sender = os.environ.get("EMAIL_SENDER", "").strip()
    password = os.environ.get("EMAIL_PASSWORD", "").strip()
    receiver_raw = os.environ.get("EMAIL_RECEIVER", "").strip()
    if not sender or not password or not receiver_raw:
        return None
    receivers = [addr.strip() for addr in receiver_raw.split(",") if addr.strip()]
    if not receivers:
        return None
    return sender, password, receivers


def _send_smtp_message(msg: EmailMessage) -> bool:
    """Send an EmailMessage via Gmail SMTP SSL."""
    config = _get_email_config()
    if config is None:
        logger.error("Email credentials (EMAIL_SENDER, EMAIL_PASSWORD, EMAIL_RECEIVER) are not set.")
        return False

    sender, password, receivers = config
    msg["From"] = sender
    msg["To"] = ", ".join(receivers)

    try:
        with smtplib.SMTP_SSL(SMTP_HOST, SMTP_PORT_SSL, timeout=30) as server:
            server.login(sender, password)
            server.send_message(msg)
        return True
    except Exception as exc:
        logger.error("Failed to send email via Gmail SMTP: %s", exc)
        return False


def format_alert_bodies(
    source_name: str,
    title: str,
    priority: str,
    analysis: dict[str, Any],
    is_revision: bool = False,
    needs_manual_review: bool = False,
) -> tuple[str, str, str]:
    """Build (subject, plain_text, html_body) for a regulatory alert."""
    priority_label = priority.upper()
    tags = [priority_label]
    if is_revision:
        tags.append("REVISION")
    if needs_manual_review:
        tags.append("MANUAL REVIEW REQUIRED")

    subject = f"[{' | '.join(tags)}] {source_name} – {title[:110]}"
    url = analysis.get("original_document_url", "")
    category = analysis.get("category", "General")
    doc_date = analysis.get("publication_and_effective_dates", "As stated in the original notification")
    what_changed = analysis.get("what_changed", "")
    prev_vs_new = analysis.get("previous_vs_new_rule", "")
    solar_impact = analysis.get("impact_solar_developers", "")
    wind_impact = analysis.get("impact_wind_developers", "")
    oa_impact = analysis.get("impact_open_access_consumers", "")
    financial = analysis.get("financial_implications", "")
    deadlines = analysis.get("compliance_deadlines", "")
    action = analysis.get("recommended_action", "")
    page_refs = analysis.get("exact_page_references", "")
    clause_diff = analysis.get("clause_diff", "")
    ai_available = analysis.get("ai_available", True)
    ai_error = analysis.get("ai_error")

    plain_lines = [
        "New Gujarat Regulatory Notification",
        f"Priority: {priority.capitalize()}",
        f"{source_name} – {title}",
        "",
        f"Authority: {analysis.get('authority_and_doc_number', source_name)}",
        f"Category: {category}",
        f"Document date: {doc_date}",
        "",
        "What changed?",
        what_changed,
        "",
        f"Previous vs New Rule: {prev_vs_new}",
        "",
        "Business impact",
        f"- Solar developers: {solar_impact}",
        f"- Wind developers: {wind_impact}",
        f"- Open-access consumers: {oa_impact}",
        f"- Financial implications: {financial}",
        "",
        "Action required",
        f"- Compliance deadlines: {deadlines}",
        f"- Recommended action: {action}",
        f"- Exact page references: {page_refs}",
    ]
    if clause_diff:
        plain_lines.extend(["", "Clause Changes (Revision)", clause_diff])
    if not ai_available and ai_error:
        plain_lines.extend(["", f"Note: AI analysis unavailable ({ai_error})."])
    plain_lines.extend(["", f"Original government document: {url}"])
    plain_text = "\n".join(plain_lines)

    badge_color = "#b91c1c" if priority.lower() == "critical" else "#d97706"
    esc = html.escape
    revision_html = (
        f"""
        <div style="background:#fef3c7;border-left:4px solid #d97706;padding:12px;margin:12px 0;">
          <strong>Revision Detected — Clause Changes:</strong><br/>
          {esc(clause_diff)}
        </div>
        """
        if clause_diff
        else ""
    )
    ai_note_html = (
        f'<p style="color:#92400e;font-size:13px;"><em>Note: AI analysis unavailable ({esc(str(ai_error))}).</em></p>'
        if (not ai_available and ai_error)
        else ""
    )

    html_body = f"""<!DOCTYPE html>
<html>
<body style="font-family:Arial,Helvetica,sans-serif;color:#1f2937;line-height:1.5;max-width:720px;margin:0 auto;padding:16px;">
  <div style="border:1px solid #e5e7eb;border-radius:8px;padding:20px;">
    <p style="margin:0 0 8px 0;font-size:13px;color:#6b7280;">New Gujarat Regulatory Notification</p>
    <span style="display:inline-block;background:{badge_color};color:#ffffff;font-size:12px;font-weight:bold;padding:3px 10px;border-radius:999px;text-transform:uppercase;">
      {esc(priority)}
    </span>
    <h2 style="margin:12px 0 16px 0;color:#111827;">{esc(source_name)} – {esc(title)}</h2>

    <table style="width:100%;border-collapse:collapse;margin-bottom:16px;font-size:14px;">
      <tr><td style="padding:4px 8px 4px 0;font-weight:bold;width:160px;">Authority:</td><td style="padding:4px 0;">{esc(str(analysis.get('authority_and_doc_number', source_name)))}</td></tr>
      <tr><td style="padding:4px 8px 4px 0;font-weight:bold;">Category:</td><td style="padding:4px 0;">{esc(category)}</td></tr>
      <tr><td style="padding:4px 8px 4px 0;font-weight:bold;">Document date:</td><td style="padding:4px 0;">{esc(doc_date)}</td></tr>
    </table>

    <h3 style="margin:16px 0 6px 0;color:#111827;">What changed?</h3>
    <p style="margin:0 0 8px 0;">{esc(what_changed)}</p>
    <p style="margin:0 0 12px 0;font-size:14px;color:#374151;"><strong>Previous vs. New Rule:</strong> {esc(prev_vs_new)}</p>

    {revision_html}

    <h3 style="margin:16px 0 6px 0;color:#111827;">Business impact</h3>
    <ul style="margin:0 0 12px 0;padding-left:20px;">
      <li><strong>Solar developers:</strong> {esc(solar_impact)}</li>
      <li><strong>Wind developers:</strong> {esc(wind_impact)}</li>
      <li><strong>Open-access consumers:</strong> {esc(oa_impact)}</li>
      <li><strong>Financial implications:</strong> {esc(financial)}</li>
    </ul>

    <h3 style="margin:16px 0 6px 0;color:#111827;">Action required</h3>
    <ul style="margin:0 0 12px 0;padding-left:20px;">
      <li><strong>Compliance deadlines:</strong> {esc(deadlines)}</li>
      <li><strong>Recommended action:</strong> {esc(action)}</li>
      <li><strong>Page references:</strong> {esc(page_refs)}</li>
    </ul>

    {ai_note_html}

    <p style="margin:18px 0 0 0;">
      <a href="{esc(url)}" style="display:inline-block;background:#0f766e;color:#ffffff;text-decoration:none;padding:10px 16px;border-radius:6px;font-weight:bold;">
        View Original Government Document (PDF)
      </a>
    </p>
  </div>
</body>
</html>"""

    return subject, plain_text, html_body


def send_regulatory_alert(
    source_name: str,
    title: str,
    priority: str,
    analysis: dict[str, Any],
    is_revision: bool = False,
    needs_manual_review: bool = False,
) -> bool:
    """Send an immediate regulatory alert email."""
    subject, plain_text, html_body = format_alert_bodies(
        source_name=source_name,
        title=title,
        priority=priority,
        analysis=analysis,
        is_revision=is_revision,
        needs_manual_review=needs_manual_review,
    )
    msg = EmailMessage()
    msg["Subject"] = subject
    msg.set_content(plain_text)
    msg.add_alternative(html_body, subtype="html")
    return _send_smtp_message(msg)


def send_weekly_digest(items: list[dict[str, Any]], week_label: str) -> bool:
    """Send a consolidated Sunday 6 PM IST weekly digest of all updates discovered this week."""
    if not items:
        return True

    subject = f"Gujarat Renewable Energy Weekly Digest ({week_label}) – {len(items)} Update(s)"
    plain_lines = [f"Gujarat Renewable Energy Weekly Digest — {week_label}", ""]
    html_rows: list[str] = []
    esc = html.escape

    for idx, item in enumerate(items, start=1):
        source = item.get("source_name", "Unknown")
        title = item.get("title", "Untitled")
        category = item.get("category", "General")
        summary = item.get("what_changed", "")
        url = item.get("url", "")
        plain_lines.append(f"{idx}. [{source} | {category}] {title}")
        plain_lines.append(f"   Summary: {summary}")
        plain_lines.append(f"   Link: {url}\n")

        html_rows.append(
            f"<li><strong>[{esc(source)} | {esc(category)}]</strong> {esc(title)}<br/>"
            f"<span style='color:#374151;'>{esc(summary)}</span><br/>"
            f"<a href='{esc(url)}'>Original Document</a></li>"
        )

    html_body = (
        f"<html><body style='font-family:Arial,sans-serif;max-width:720px;margin:0 auto;'>"
        f"<h2>Gujarat Renewable Energy Weekly Digest ({esc(week_label)})</h2>"
        f"<p>{len(items)} regulatory update(s) detected this week:</p>"
        f"<ol>{''.join(html_rows)}</ol>"
        f"</body></html>"
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg.set_content("\n".join(plain_lines))
    msg.add_alternative(html_body, subtype="html")
    return _send_smtp_message(msg)


def send_health_check_email(
    date_label: str,
    total_sources: int,
    failed_sources: dict[str, int],
    total_tracked_docs: int,
) -> bool:
    """Send a weekly system health check email so silent failures never go unnoticed."""
    failing_list = [f"{name} ({count} consecutive failures)" for name, count in failed_sources.items() if count > 0]
    status = "DEGRADED" if failing_list else "HEALTHY"
    subject = f"[{status}] Gujarat Energy Monitor Weekly Health Check ({date_label})"

    plain_lines = [
        f"Gujarat Energy Monitor — Weekly Health Check ({date_label})",
        f"Status: {status}",
        f"Configured sources: {total_sources}",
        f"Total tracked documents in database: {total_tracked_docs}",
        "",
    ]
    if failing_list:
        plain_lines.append("Sources with errors:")
        plain_lines.extend(f"- {entry}" for entry in failing_list)
    else:
        plain_lines.append("All monitored government sources responded normally.")

    html_body = (
        f"<html><body style='font-family:Arial,sans-serif;'>"
        f"<h2>Gujarat Energy Monitor — Weekly Health Check ({html.escape(date_label)})</h2>"
        f"<p><strong>Status:</strong> {status}</p>"
        f"<p><strong>Configured sources:</strong> {total_sources}<br/>"
        f"<strong>Tracked documents:</strong> {total_tracked_docs}</p>"
        + (
            "<p><strong>Failing sources:</strong></p><ul>"
            + "".join(f"<li>{html.escape(e)}</li>" for e in failing_list)
            + "</ul>"
            if failing_list
            else "<p>All monitored government sources responded normally.</p>"
        )
        + "</body></html>"
    )

    msg = EmailMessage()
    msg["Subject"] = subject
    msg.set_content("\n".join(plain_lines))
    msg.add_alternative(html_body, subtype="html")
    return _send_smtp_message(msg)
