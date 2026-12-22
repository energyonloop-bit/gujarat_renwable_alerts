"""Main orchestrator for the Gujarat Renewable Energy Regulatory Monitor."""

from __future__ import annotations

import argparse
import json
import logging
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from monitor.ai_analyzer import analyze_document
from monitor.crawler import build_session, crawl_source
from monitor.document_reader import extract_text_from_pdf
from monitor.email_sender import (
    send_health_check_email,
    send_regulatory_alert,
    send_weekly_digest,
)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger(__name__)

IST = timezone(timedelta(hours=5, minutes=30))
DEFAULT_SOURCES_PATH = Path("sources.json")
DEFAULT_DB_PATH = Path("database.json")
MAX_STORED_TEXT_CHARS = 20000


def load_json(path: Path, default: dict[str, Any]) -> dict[str, Any]:
    """Load JSON file or return a copy of default if missing."""
    if not path.exists():
        return json.loads(json.dumps(default))
    with path.open("r", encoding="utf-8") as fh:
        data = json.load(fh)
    for key, value in default.items():
        if key not in data:
            data[key] = json.loads(json.dumps(value))
    return data


def save_json(path: Path, data: dict[str, Any]) -> None:
    """Write JSON data cleanly with UTF-8 encoding."""
    tmp_path = path.with_suffix(".json.tmp")
    with tmp_path.open("w", encoding="utf-8") as fh:
        json.dump(data, fh, indent=2, ensure_ascii=False)
        fh.write("\n")
    tmp_path.replace(path)


def _retry_failed_notifications(db: dict[str, Any]) -> None:
    """Retry any email notifications that failed in previous runs."""
    pending = db.get("failed_notifications", [])
    if not pending:
        return

    still_failed: list[dict[str, Any]] = []
    for item in pending:
        sent = send_regulatory_alert(
            source_name=item["source_name"],
            title=item["title"],
            priority=item["priority"],
            analysis=item["analysis"],
            is_revision=item.get("is_revision", False),
            needs_manual_review=item.get("needs_manual_review", False),
        )
        if not sent:
            still_failed.append(item)
        else:
            logger.info("Successfully retried failed notification for %s", item["title"])
    db["failed_notifications"] = still_failed


def run_monitor(
    sources_path: Path = DEFAULT_SOURCES_PATH,
    db_path: Path = DEFAULT_DB_PATH,
    bootstrap: bool = False,
    now_utc: datetime | None = None,
) -> dict[str, int]:
    """Execute one full monitoring cycle across all enabled sources."""
    current_utc = now_utc or datetime.now(timezone.utc)
    current_ist = current_utc.astimezone(IST)
    today_ist_str = current_ist.strftime("%Y-%m-%d")
    current_week_ist = current_ist.strftime("%G-W%V")

    default_db: dict[str, Any] = {
        "documents": {},
        "pending_digest": [],
        "failed_notifications": [],
        "health": {
            "last_run_utc": None,
            "last_digest_week_ist": None,
            "last_health_check_week_ist": None,
            "source_failures": {},
            "consecutive_failures": 0,
        },
    }
    sources_data = load_json(sources_path, {"sources": []})
    db = load_json(db_path, default_db)

    if not bootstrap:
        _retry_failed_notifications(db)

    sources = [s for s in sources_data.get("sources", []) if s.get("enabled", True)]
    docs_db: dict[str, dict[str, Any]] = db["documents"]
    source_failures: dict[str, int] = db["health"].setdefault("source_failures", {})

    stats = {
        "sources_checked": 0,
        "new_documents": 0,
        "revisions": 0,
        "emails_sent": 0,
        "email_failures": 0,
        "crawl_errors": 0,
    }

    session = build_session()
    try:
        for source in sources:
            stats["sources_checked"] += 1
            source_name = source["name"]
            logger.info("Crawling %s (%s)...", source_name, source["url"])

            crawl_res = crawl_source(
                source=source,
                existing_docs=docs_db,
                session=session,
            )

            if crawl_res.errors:
                stats["crawl_errors"] += len(crawl_res.errors)
                source_failures[source_name] = source_failures.get(source_name, 0) + 1
            else:
                source_failures[source_name] = 0

            for doc in crawl_res.documents:
                if doc.is_revision:
                    stats["revisions"] += 1
                else:
                    stats["new_documents"] += 1

                text_res = extract_text_from_pdf(doc.content_bytes)

                if bootstrap:
                    # Seed database without running Gemini or sending emails
                    docs_db[doc.doc_id] = {
                        "url": doc.url,
                        "title": doc.title,
                        "source_name": doc.source_name,
                        "category": doc.source_category,
                        "content_hash": doc.content_hash,
                        "published_date": doc.published_date,
                        "etag": doc.etag,
                        "last_modified": doc.last_modified,
                        "content_length": doc.content_length,
                        "extracted_text": text_res.text[:MAX_STORED_TEXT_CHARS],
                        "first_seen_utc": current_utc.isoformat(),
                        "last_updated_utc": current_utc.isoformat(),
                    }
                    continue

                analysis_res = analyze_document(
                    source_name=doc.source_name,
                    title=doc.title,
                    url=doc.url,
                    text=text_res.text,
                    published_date=doc.published_date,
                    source_category=doc.source_category,
                    needs_manual_review=text_res.needs_manual_review,
                    extraction_error=text_res.error,
                    is_revision=doc.is_revision,
                    previous_text=doc.previous_text,
                )
                analysis_dict = analysis_res.to_dict()

                sent = send_regulatory_alert(
                    source_name=doc.source_name,
                    title=doc.title,
                    priority=doc.priority,
                    analysis=analysis_dict,
                    is_revision=doc.is_revision,
                    needs_manual_review=text_res.needs_manual_review,
                )
                if sent:
                    stats["emails_sent"] += 1
                else:
                    stats["email_failures"] += 1
                    db["failed_notifications"].append(
                        {
                            "source_name": doc.source_name,
                            "title": doc.title,
                            "priority": doc.priority,
                            "analysis": analysis_dict,
                            "is_revision": doc.is_revision,
                            "needs_manual_review": text_res.needs_manual_review,
                            "queued_at_utc": current_utc.isoformat(),
                        }
                    )

                existing_first_seen = (
                    docs_db.get(doc.doc_id, {}).get("first_seen_utc")
                    or current_utc.isoformat()
                )
                docs_db[doc.doc_id] = {
                    "url": doc.url,
                    "title": doc.title,
                    "source_name": doc.source_name,
                    "category": analysis_res.category,
                    "content_hash": doc.content_hash,
                    "published_date": doc.published_date,
                    "etag": doc.etag,
                    "last_modified": doc.last_modified,
                    "content_length": doc.content_length,
                    "extracted_text": text_res.text[:MAX_STORED_TEXT_CHARS],
                    "first_seen_utc": existing_first_seen,
                    "last_updated_utc": current_utc.isoformat(),
                }

                db["pending_digest"].append(
                    {
                        "source_name": doc.source_name,
                        "title": doc.title,
                        "category": analysis_res.category,
                        "what_changed": analysis_res.what_changed,
                        "url": doc.url,
                        "detected_at_ist": current_ist.isoformat(),
                    }
                )
    finally:
        session.close()

    # Weekly digest & health check every Sunday at 6:00 PM IST (weekday() == 6)
    is_sunday_evening = current_ist.weekday() == 6 and current_ist.hour >= 18
    if (
        not bootstrap
        and is_sunday_evening
        and db["health"].get("last_digest_week_ist") != current_week_ist
    ):
        if db["pending_digest"]:
            if send_weekly_digest(db["pending_digest"], f"{current_week_ist} ({today_ist_str})"):
                db["pending_digest"] = []
                db["health"]["last_digest_week_ist"] = current_week_ist
        else:
            db["health"]["last_digest_week_ist"] = current_week_ist

    if (
        not bootstrap
        and is_sunday_evening
        and db["health"].get("last_health_check_week_ist") != current_week_ist
    ):
        if send_health_check_email(
            date_label=f"{current_week_ist} ({today_ist_str})",
            total_sources=len(sources),
            failed_sources=source_failures,
            total_tracked_docs=len(docs_db),
        ):
            db["health"]["last_health_check_week_ist"] = current_week_ist

    db["health"]["last_run_utc"] = current_utc.isoformat()
    save_json(db_path, db)
    logger.info("Monitoring run complete: %s", stats)
    return stats


def main() -> None:
    """CLI entrypoint."""
    parser = argparse.ArgumentParser(
        description="Gujarat Renewable Energy Regulatory Monitor"
    )
    parser.add_argument(
        "--bootstrap",
        action="store_true",
        help="Seed database.json with existing documents without sending emails.",
    )
    args = parser.parse_args()
    bootstrap_env = os.environ.get("BOOTSTRAP_MODE", "").lower() in ("1", "true", "yes")
    run_monitor(bootstrap=args.bootstrap or bootstrap_env)


if __name__ == "__main__":
    main()
