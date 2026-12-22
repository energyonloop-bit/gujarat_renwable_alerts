"""Comprehensive unit tests for Gujarat Renewable Energy Regulatory Monitor."""

from __future__ import annotations

import json
import sys
import tempfile
import types
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import MagicMock, patch

# Provide lightweight stubs only if bs4/pypdf are not installed in the local test environment
if "bs4" not in sys.modules:
    import re
    from html.parser import HTMLParser

    class _AnchorProxy:
        def __init__(self, href: str, text: str, title: str = "", rel: list[str] | None = None):
            self._attrs = {"href": href, "title": title, "rel": rel or []}
            self._text = text

        def __getitem__(self, key: str) -> str:
            return self._attrs[key]  # type: ignore[return-value]

        def get(self, key: str, default=None):
            return self._attrs.get(key, default)

        def get_text(self, sep: str = " ", strip: bool = False) -> str:
            return self._text.strip() if strip else self._text

        def find_parent(self, tags):
            return self

    class _MiniHTMLParser(HTMLParser):
        def __init__(self):
            super().__init__()
            self.anchors: list[_AnchorProxy] = []
            self._in_a = False
            self._href = ""
            self._title = ""
            self._rel: list[str] = []
            self._chunks: list[str] = []

        def handle_starttag(self, tag, attrs):
            if tag.lower() == "a":
                attr_map = dict(attrs)
                if "href" in attr_map:
                    self._in_a = True
                    self._href = attr_map["href"]
                    self._title = attr_map.get("title", "")
                    self._rel = attr_map.get("rel", "").split()
                    self._chunks = []

        def handle_data(self, data):
            if self._in_a:
                self._chunks.append(data)

        def handle_endtag(self, tag):
            if tag.lower() == "a" and self._in_a:
                self.anchors.append(
                    _AnchorProxy(
                        href=self._href,
                        text=" ".join("".join(self._chunks).split()),
                        title=self._title,
                        rel=self._rel,
                    )
                )
                self._in_a = False

    class _StubBeautifulSoup:
        def __init__(self, html: str, parser: str = "lxml"):
            p = _MiniHTMLParser()
            p.feed(html)
            self._anchors = p.anchors

        def find_all(self, tag: str, href: bool = False):
            if tag == "a":
                return self._anchors
            return []

    bs4_mod = types.ModuleType("bs4")
    bs4_mod.BeautifulSoup = _StubBeautifulSoup  # type: ignore[attr-defined]
    sys.modules["bs4"] = bs4_mod

if "pypdf" not in sys.modules:
    class _StubPage:
        def __init__(self, text: str):
            self._text = text

        def extract_text(self) -> str:
            return self._text

    class _StubPdfReader:
        def __init__(self, stream):
            raw = stream.read()
            if b"CORRUPT" in raw:
                raise ValueError("Corrupt PDF")
            if b"SCANNED_PDF" in raw:
                self.pages = [_StubPage("")]
            else:
                decoded = raw.decode("utf-8", errors="ignore")
                self.pages = [_StubPage(decoded)]

    pypdf_mod = types.ModuleType("pypdf")
    pypdf_mod.PdfReader = _StubPdfReader  # type: ignore[attr-defined]
    sys.modules["pypdf"] = pypdf_mod

from monitor.ai_analyzer import analyze_document
from monitor.crawler import build_session, crawl_source, safe_request
from monitor.document_reader import extract_text_from_pdf
from monitor.email_sender import format_alert_bodies
from monitor.main import run_monitor


def _mock_response(
    content: bytes = b"",
    text: str = "",
    status_code: int = 200,
    headers: dict[str, str] | None = None,
):
    resp = MagicMock()
    resp.status_code = status_code
    resp.headers = headers or {}
    resp.content = content if content else text.encode("utf-8")
    resp.text = text
    resp.raise_for_status = MagicMock()
    return resp


class TestRegulatoryMonitor(unittest.TestCase):
    def setUp(self) -> None:
        self.tmpdir = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self.tmpdir.name)
        self.sources_path = self.tmp_path / "sources.json"
        self.db_path = self.tmp_path / "database.json"

        self.sources_path.write_text(
            json.dumps(
                {
                    "sources": [
                        {
                            "name": "GERC",
                            "category": "Regulator",
                            "url": "https://www.gercin.org/orders",
                            "priority": "critical",
                            "enabled": True,
                        }
                    ]
                }
            ),
            encoding="utf-8",
        )
        self.db_path.write_text(
            json.dumps(
                {
                    "documents": {},
                    "pending_digest": [],
                    "failed_notifications": [],
                    "health": {
                        "last_run_utc": None,
                        "last_digest_date_ist": None,
                        "last_health_check_date_ist": None,
                        "source_failures": {},
                        "consecutive_failures": 0,
                    },
                }
            ),
            encoding="utf-8",
        )

    def tearDown(self) -> None:
        self.tmpdir.cleanup()

    def test_1_and_2_new_circular_and_unchanged_no_duplicate(self):
        """New circular published -> detected & emailed; unchanged -> no duplicate email."""
        listing_html = (
            '<html><body>'
            '<a href="/files/order_2026_01.pdf">GERC Open Access Tariff Order 18-12-2026</a>'
            '</body></html>'
        )
        pdf_bytes = (
            b"%PDF-1.4\nGERC Order No 12 of 2026: Green Open Access wheeling charges "
            b"revised to Rs 0.45/kWh effective 01-01-2027."
        )

        def fake_request(session, method, url, **kwargs):
            if url == "https://www.gercin.org/orders":
                return _mock_response(text=listing_html, headers={"Content-Type": "text/html"})
            if method == "HEAD":
                return _mock_response(
                    headers={"ETag": '"v1"', "Content-Length": str(len(pdf_bytes))}
                )
            return _mock_response(
                content=pdf_bytes,
                headers={
                    "Content-Type": "application/pdf",
                    "ETag": '"v1"',
                    "Content-Length": str(len(pdf_bytes)),
                },
            )

        with patch("monitor.crawler.safe_request", side_effect=fake_request), patch(
            "monitor.main.send_regulatory_alert", return_value=True
        ) as mock_email:
            stats1 = run_monitor(self.sources_path, self.db_path)
            self.assertEqual(stats1["new_documents"], 1)
            self.assertEqual(stats1["emails_sent"], 1)
            self.assertEqual(mock_email.call_count, 1)

            # Second run with unchanged circular -> no duplicate email
            stats2 = run_monitor(self.sources_path, self.db_path)
            self.assertEqual(stats2["new_documents"], 0)
            self.assertEqual(stats2["revisions"], 0)
            self.assertEqual(stats2["emails_sent"], 0)
            self.assertEqual(mock_email.call_count, 1)

    def test_3_same_pdf_uploaded_again_different_url_no_duplicate(self):
        """Same PDF uploaded under a different URL -> no duplicate email."""
        pdf_bytes = b"%PDF-1.4\nIdentical GUVNL circular content for duplicate test."
        html_v1 = '<a href="/files/circular_a.pdf">GUVNL Circular A</a>'
        html_v2 = (
            '<a href="/files/circular_a.pdf">GUVNL Circular A</a>'
            '<a href="/files/circular_b_copy.pdf">GUVNL Circular B Copy</a>'
        )
        state = {"html": html_v1}

        def fake_request(session, method, url, **kwargs):
            if url == "https://www.gercin.org/orders":
                return _mock_response(text=state["html"], headers={"Content-Type": "text/html"})
            return _mock_response(content=pdf_bytes, headers={"Content-Type": "application/pdf"})

        with patch("monitor.crawler.safe_request", side_effect=fake_request), patch(
            "monitor.main.send_regulatory_alert", return_value=True
        ) as mock_email:
            run_monitor(self.sources_path, self.db_path)
            self.assertEqual(mock_email.call_count, 1)

            state["html"] = html_v2
            stats2 = run_monitor(self.sources_path, self.db_path)
            self.assertEqual(stats2["new_documents"], 0)
            self.assertEqual(mock_email.call_count, 1)

    def test_4_existing_pdf_amended_detects_revision(self):
        """Existing PDF amended -> detects revision and passes previous_text."""
        listing_html = '<a href="/files/oa_rules.pdf">Open Access Rules</a>'
        pdf_v1 = b"%PDF-1.4\nClause 4: Banking charges shall be 8% of banked energy."
        pdf_v2 = b"%PDF-1.4\nClause 4: Banking charges revised to 10% of banked energy."
        state = {"pdf": pdf_v1, "etag": '"v1"'}

        def fake_request(session, method, url, **kwargs):
            if url == "https://www.gercin.org/orders":
                return _mock_response(text=listing_html, headers={"Content-Type": "text/html"})
            if method == "HEAD":
                return _mock_response(headers={"ETag": state["etag"]})
            return _mock_response(
                content=state["pdf"],
                headers={"Content-Type": "application/pdf", "ETag": state["etag"]},
            )

        with patch("monitor.crawler.safe_request", side_effect=fake_request), patch(
            "monitor.main.send_regulatory_alert", return_value=True
        ) as mock_email:
            run_monitor(self.sources_path, self.db_path)
            state["pdf"] = pdf_v2
            state["etag"] = '"v2"'
            stats2 = run_monitor(self.sources_path, self.db_path)
            self.assertEqual(stats2["revisions"], 1)
            self.assertEqual(mock_email.call_count, 2)
            self.assertTrue(mock_email.call_args_list[1].kwargs["is_revision"])

    def test_5_scanned_pdf_triggers_manual_review_alert(self):
        """Scanned PDF where OCR is unavailable -> needs_manual_review=True alert."""
        scanned_bytes = b"%PDF-1.4\nSCANNED_PDF"
        with patch("monitor.document_reader._ocr_pdf_bytes", side_effect=RuntimeError("no tesseract")):
            res = extract_text_from_pdf(scanned_bytes)
        self.assertTrue(res.needs_manual_review)

        analysis = analyze_document(
            source_name="GEDA",
            title="Scanned Solar Notification",
            url="https://geda.gujarat.gov.in/scan.pdf",
            text=res.text,
            needs_manual_review=res.needs_manual_review,
            extraction_error=res.error,
        )
        self.assertFalse(analysis.ai_available)
        self.assertIn("Manual review is required", analysis.what_changed)
        subject, _, _ = format_alert_bodies(
            "GEDA", "Scanned Solar Notification", "high", analysis.to_dict(), needs_manual_review=True
        )
        self.assertIn("MANUAL REVIEW REQUIRED", subject)

    def test_6_website_unavailable_logs_failure_and_continues(self):
        """Website unavailable -> logs failure in health stats without crashing."""
        def failing_request(session, method, url, **kwargs):
            raise ConnectionError("Connection timed out")

        with patch("monitor.crawler.safe_request", side_effect=failing_request):
            stats = run_monitor(self.sources_path, self.db_path)

        self.assertEqual(stats["crawl_errors"], 1)
        db = json.loads(self.db_path.read_text(encoding="utf-8"))
        self.assertEqual(db["health"]["source_failures"]["GERC"], 1)

    def test_7_gemini_quota_exceeded_still_sends_alert(self):
        """Gemini quota exceeded -> sends document alert without AI summary."""
        mock_client = MagicMock()
        mock_client.models.generate_content.side_effect = RuntimeError("429 RESOURCE_EXHAUSTED")

        analysis = analyze_document(
            source_name="MNRE",
            title="ALMM List Update",
            url="https://mnre.gov.in/almm.pdf",
            text="[Page 1]\nMNRE hereby notifies the updated ALMM list for solar PV modules.",
            client=mock_client,
        )
        self.assertFalse(analysis.ai_available)
        self.assertIn("429 RESOURCE_EXHAUSTED", analysis.ai_error or "")
        self.assertIn("ALMM List Update", analysis.what_changed)

    def test_8_email_unavailable_queues_and_retries_next_run(self):
        """Email service unavailable -> queues failed notification and retries next run."""
        listing_html = '<a href="/files/retry_notice.pdf">GETCO Grid Notice</a>'
        pdf_bytes = b"%PDF-1.4\nGETCO notice regarding 220kV substation connectivity."

        def fake_request(session, method, url, **kwargs):
            if url == "https://www.gercin.org/orders":
                return _mock_response(text=listing_html, headers={"Content-Type": "text/html"})
            if method == "HEAD":
                return _mock_response(headers={"ETag": '"v1"'})
            return _mock_response(
                content=pdf_bytes,
                headers={"Content-Type": "application/pdf", "ETag": '"v1"'},
            )

        with patch("monitor.crawler.safe_request", side_effect=fake_request), patch(
            "monitor.main.send_regulatory_alert", return_value=False
        ):
            stats1 = run_monitor(self.sources_path, self.db_path)
            self.assertEqual(stats1["email_failures"], 1)

        db_after_fail = json.loads(self.db_path.read_text(encoding="utf-8"))
        self.assertEqual(len(db_after_fail["failed_notifications"]), 1)

        # Next run: email service recovers
        with patch("monitor.crawler.safe_request", side_effect=fake_request), patch(
            "monitor.main.send_regulatory_alert", return_value=True
        ) as mock_retry:
            run_monitor(self.sources_path, self.db_path)
            self.assertEqual(mock_retry.call_count, 1)

        db_after_retry = json.loads(self.db_path.read_text(encoding="utf-8"))
        self.assertEqual(len(db_after_retry["failed_notifications"]), 0)

    def test_9_weekly_digest_and_health_check_sunday_6pm_ist(self):
        """Weekly digest & health check are skipped on weekdays and sent on Sunday 18:00 IST."""
        listing_html = '<a href="/files/digest_doc.pdf">SLDC DSM Circular</a>'
        pdf_bytes = b"%PDF-1.4\nSLDC DSM circular on deviation settlement mechanism."

        def fake_request(session, method, url, **kwargs):
            if url == "https://www.gercin.org/orders":
                return _mock_response(text=listing_html, headers={"Content-Type": "text/html"})
            return _mock_response(content=pdf_bytes, headers={"Content-Type": "application/pdf"})

        # Friday 2026-12-18 12:35 UTC == 18:05 IST -> should NOT send weekly digest/health check
        friday_time = datetime(2026, 12, 18, 12, 35, tzinfo=timezone.utc)
        # Sunday 2026-12-20 12:35 UTC == 18:05 IST -> SHOULD send weekly digest/health check once
        sunday_time = datetime(2026, 12, 20, 12, 35, tzinfo=timezone.utc)

        with patch("monitor.crawler.safe_request", side_effect=fake_request), patch(
            "monitor.main.send_regulatory_alert", return_value=True
        ), patch("monitor.main.send_weekly_digest", return_value=True) as mock_digest, patch(
            "monitor.main.send_health_check_email", return_value=True
        ) as mock_health:
            run_monitor(self.sources_path, self.db_path, now_utc=friday_time)
            self.assertEqual(mock_digest.call_count, 0)
            self.assertEqual(mock_health.call_count, 0)

            run_monitor(self.sources_path, self.db_path, now_utc=sunday_time)
            self.assertEqual(mock_digest.call_count, 1)
            self.assertEqual(mock_health.call_count, 1)

            # Running again later the same Sunday does not duplicate weekly emails
            run_monitor(self.sources_path, self.db_path, now_utc=sunday_time)
            self.assertEqual(mock_digest.call_count, 1)
            self.assertEqual(mock_health.call_count, 1)

    def test_10_ssl_fallback_caches_trusted_host(self):
        """SSL error on a trusted gov host caches verify=False for subsequent requests."""
        import requests as real_requests

        session = build_session()
        ok_resp = _mock_response(text="ok")

        def fake_session_request(method, url, **kwargs):
            if kwargs.get("verify", True) is not False:
                raise real_requests.exceptions.SSLError("unable to get local issuer certificate")
            return ok_resp

        with patch.object(session, "request", side_effect=fake_session_request) as mock_req:
            r1 = safe_request(
                session, "GET", "https://www.gercin.org/orders", trusted_host="www.gercin.org"
            )
            r2 = safe_request(
                session, "GET", "https://www.gercin.org/files/a.pdf", trusted_host="www.gercin.org"
            )
            self.assertIs(r1, ok_resp)
            self.assertIs(r2, ok_resp)
            # First call: 1 failed verify=True + 1 fallback verify=False; second call: straight to verify=False
            self.assertEqual(mock_req.call_count, 3)


if __name__ == "__main__":
    unittest.main()
