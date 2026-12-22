"""Web crawler for Gujarat & Central renewable energy regulatory websites."""

from __future__ import annotations

import hashlib
import logging
import re
import ssl
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urljoin, urlparse, urlunparse

import certifi
import requests
import urllib3
from bs4 import BeautifulSoup
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

logger = logging.getLogger(__name__)

DOCUMENT_EXTENSIONS = (".pdf", ".doc", ".docx", ".xls", ".xlsx")
REGULATORY_KEYWORDS = (
    "circular",
    "notification",
    "order",
    "notice",
    "tender",
    "regulation",
    "amendment",
    "guideline",
    "tariff",
    "open-access",
    "open_access",
    "openaccess",
    "dsm",
    "abt",
    "ppa",
    "gr",
    "pdf",
    "download",
    "viewfile",
    "press-release",
    "public-notice",
)
SKIP_EXTENSIONS = (
    ".jpg",
    ".jpeg",
    ".png",
    ".gif",
    ".svg",
    ".css",
    ".js",
    ".ico",
    ".mp4",
    ".mp3",
    ".zip",
)
DATE_PATTERNS = [
    re.compile(r"\b(\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4})\b"),
    re.compile(
        r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(
        r"\b((?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{1,2},?\s+\d{4})\b",
        re.IGNORECASE,
    ),
    re.compile(r"\b(\d{4}-\d{2}-\d{2})\b"),
]

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/pdf,*/*;q=0.8",
    "Accept-Language": "en-IN,en-US;q=0.9,en;q=0.8",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
}


@dataclass
class DiscoveredDocument:
    """Represents a newly discovered or revised regulatory document."""

    doc_id: str
    url: str
    title: str
    source_name: str
    source_category: str
    priority: str
    content_hash: str
    content_bytes: bytes
    content_type: str
    published_date: str | None = None
    etag: str | None = None
    last_modified: str | None = None
    content_length: str | None = None
    is_revision: bool = False
    previous_hash: str | None = None
    previous_text: str | None = None


@dataclass
class CrawlError:
    """Represents a failure while crawling a source."""

    source_name: str
    url: str
    error: str


@dataclass
class CrawlResult:
    """Aggregated result of crawling a source."""

    documents: list[DiscoveredDocument] = field(default_factory=list)
    errors: list[CrawlError] = field(default_factory=list)
    checked_links: int = 0


class _GovTLSAdapter(HTTPAdapter):
    """HTTPAdapter enabling OpenSSL legacy server connect for older Indian gov servers."""

    def __init__(self, ssl_context: ssl.SSLContext | None = None, **kwargs: Any) -> None:
        self._ssl_context = ssl_context
        super().__init__(**kwargs)

    def init_poolmanager(self, *args: Any, **kwargs: Any) -> Any:
        if self._ssl_context is not None:
            kwargs["ssl_context"] = self._ssl_context
        return super().init_poolmanager(*args, **kwargs)


def _create_gov_ssl_context(verify: bool = True) -> ssl.SSLContext:
    """Create an SSLContext compatible with older government TLS servers on OpenSSL 3."""
    if verify:
        ctx = ssl.create_default_context(cafile=certifi.where())
    else:
        ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
    ctx.options |= getattr(ssl, "OP_LEGACY_SERVER_CONNECT", 0x4)
    try:
        ctx.set_ciphers("DEFAULT@SECLEVEL=1")
    except ssl.SSLError:
        pass
    return ctx


def build_session(retries: int = 2, backoff_factor: float = 0.3) -> requests.Session:
    """Create a requests Session using certifi CA bundle without retrying SSL/timeout errors."""
    session = requests.Session()
    session.verify = certifi.where()
    session.headers.update(DEFAULT_HEADERS)
    # connect=0, read=0 ensures deterministic SSL/timeout errors fail immediately;
    # only transient HTTP 429/5xx status codes are retried.
    retry_strategy = Retry(
        total=retries,
        connect=0,
        read=0,
        status=retries,
        backoff_factor=backoff_factor,
        status_forcelist=[429, 500, 502, 503, 504],
        allowed_methods=["HEAD", "GET"],
    )
    verified_adapter = _GovTLSAdapter(
        ssl_context=_create_gov_ssl_context(verify=True), max_retries=retry_strategy
    )
    unverified_adapter = _GovTLSAdapter(
        ssl_context=_create_gov_ssl_context(verify=False), max_retries=retry_strategy
    )
    session.mount("https://", verified_adapter)
    session.mount("http://", HTTPAdapter(max_retries=retry_strategy))
    session._unverified_adapter = unverified_adapter  # type: ignore[attr-defined]
    session._ssl_fallback_hosts = set()  # type: ignore[attr-defined]
    return session


def _request_with_fallback_adapter(
    session: requests.Session,
    method: str,
    url: str,
    timeout: int | tuple[int, int],
    **kwargs: Any,
) -> requests.Response:
    """Send a request using the unverified gov TLS adapter when cached."""
    urllib3.disable_warnings(urllib3.exceptions.InsecureRequestWarning)
    unverified_adapter = getattr(session, "_unverified_adapter", None)
    if unverified_adapter is not None:
        parsed = urlparse(url)
        prefix = f"{parsed.scheme}://{parsed.netloc}"
        session.mount(prefix, unverified_adapter)
    response = session.request(method, url, timeout=timeout, verify=False, **kwargs)
    response.raise_for_status()
    return response


def safe_request(
    session: requests.Session,
    method: str,
    url: str,
    timeout: int | tuple[int, int] = (8, 15),
    trusted_host: str | None = None,
    **kwargs: Any,
) -> requests.Response:
    """Perform an HTTP request with a controlled per-host SSL fallback for gov domains."""
    host = urlparse(url).netloc.lower()
    fallback_hosts: set[str] = getattr(session, "_ssl_fallback_hosts", set())

    if host in fallback_hosts:
        return _request_with_fallback_adapter(session, method, url, timeout=timeout, **kwargs)

    try:
        response = session.request(method, url, timeout=timeout, **kwargs)
        response.raise_for_status()
        return response
    except requests.exceptions.SSLError as ssl_err:
        is_trusted = trusted_host is None or host == trusted_host.lower() or host.endswith(
            f".{trusted_host.lower()}"
        )
        if not is_trusted:
            raise
        logger.warning(
            "SSL verification failed for trusted host %s (%s); caching verify=False fallback for this run.",
            host,
            ssl_err,
        )
        fallback_hosts.add(host)
        return _request_with_fallback_adapter(session, method, url, timeout=timeout, **kwargs)


def normalize_url(raw_url: str, base_url: str) -> str | None:
    """Resolve relative URL and strip fragments."""
    if not raw_url:
        return None
    raw_url = raw_url.strip()
    if raw_url.startswith(("#", "javascript:", "mailto:", "tel:")):
        return None
    joined = urljoin(base_url, raw_url)
    parsed = urlparse(joined)
    if parsed.scheme not in ("http", "https"):
        return None
    cleaned = parsed._replace(fragment="")
    return urlunparse(cleaned)


def compute_doc_id(url: str) -> str:
    """Compute a deterministic document ID from its normalized URL."""
    return hashlib.sha256(url.encode("utf-8")).hexdigest()[:24]


def compute_content_hash(data: bytes) -> str:
    """Compute SHA-256 hash of document bytes."""
    return hashlib.sha256(data).hexdigest()


def extract_date_from_text(text: str) -> str | None:
    """Extract the first recognizable publication date from surrounding text."""
    if not text:
        return None
    for pattern in DATE_PATTERNS:
        match = pattern.search(text)
        if match:
            return match.group(1).strip()
    return None


def is_candidate_document_link(url: str, link_text: str) -> bool:
    """Determine whether a hyperlink likely points to a regulatory document."""
    parsed = urlparse(url)
    path_lower = parsed.path.lower()
    if any(path_lower.endswith(ext) for ext in SKIP_EXTENSIONS):
        return False
    if any(path_lower.endswith(ext) for ext in DOCUMENT_EXTENSIONS):
        return True
    combined = f"{url.lower()} {link_text.lower()}"
    return any(keyword in combined for keyword in REGULATORY_KEYWORDS)


def extract_links_from_html(
    html: str,
    base_url: str,
) -> tuple[list[dict[str, str | None]], list[str]]:
    """Extract candidate document links and pagination links from an HTML page."""
    soup = BeautifulSoup(html, "lxml")
    doc_links: list[dict[str, str | None]] = []
    pagination_links: list[str] = []
    seen_urls: set[str] = set()

    for anchor in soup.find_all("a", href=True):
        normalized = normalize_url(anchor["href"], base_url)
        if not normalized or normalized in seen_urls:
            continue

        link_text = " ".join(anchor.get_text(" ", strip=True).split())
        anchor_title = (anchor.get("title") or "").strip()
        title = link_text or anchor_title or urlparse(normalized).path.rsplit("/", 1)[-1]

        # Check if pagination link (e.g., "Next", "2", "page=2")
        rel_vals = [r.lower() for r in (anchor.get("rel") or [])]
        is_next = (
            "next" in rel_vals
            or link_text.lower() in ("next", "next >", "»", ">")
            or ("page=" in normalized.lower() and link_text.isdigit())
        )
        if is_next and urlparse(normalized).netloc == urlparse(base_url).netloc:
            pagination_links.append(normalized)
            continue

        if is_candidate_document_link(normalized, title):
            seen_urls.add(normalized)
            # Look at parent row/list item for a date
            context_node = anchor.find_parent(["tr", "li", "div", "p"])
            context_text = (
                " ".join(context_node.get_text(" ", strip=True).split())
                if context_node
                else link_text
            )
            pub_date = extract_date_from_text(context_text)
            doc_links.append(
                {
                    "url": normalized,
                    "title": title[:250],
                    "published_date": pub_date,
                }
            )

    return doc_links, pagination_links


def _headers_unchanged(
    head_resp: requests.Response,
    existing_record: dict[str, Any],
) -> bool:
    """Return True if HEAD headers strongly indicate the remote file is unchanged."""
    etag = head_resp.headers.get("ETag")
    last_mod = head_resp.headers.get("Last-Modified")
    content_len = head_resp.headers.get("Content-Length")

    if etag and existing_record.get("etag") and etag == existing_record["etag"]:
        return True
    if (
        last_mod
        and existing_record.get("last_modified")
        and last_mod == existing_record["last_modified"]
        and content_len
        and existing_record.get("content_length") == content_len
    ):
        return True
    return False


def _is_pdf_or_doc_response(resp: requests.Response, url: str) -> bool:
    """Check if the downloaded response is a document (PDF/Office) rather than an HTML page."""
    ctype = (resp.headers.get("Content-Type") or "").lower()
    if any(
        token in ctype
        for token in ("application/pdf", "msword", "officedocument", "octet-stream")
    ):
        return True
    if urlparse(url).path.lower().endswith(DOCUMENT_EXTENSIONS):
        return True
    # Check PDF magic bytes
    return resp.content[:5] == b"%PDF-"


def crawl_source(
    source: dict[str, Any],
    existing_docs: dict[str, dict[str, Any]],
    session: requests.Session | None = None,
    max_pages: int = 2,
    max_links_per_source: int = 20,
    timeout: int | tuple[int, int] = (8, 15),
    max_seconds_per_source: float = 35.0,
) -> CrawlResult:
    """Crawl a single government source for new or amended regulatory documents."""
    result = CrawlResult()
    own_session = session is None
    if own_session:
        session = build_session()

    source_name = source["name"]
    source_category = source.get("category", "General")
    priority = source.get("priority", "high")
    start_url = source["url"]
    trusted_host = urlparse(start_url).netloc.lower()
    deadline = time.monotonic() + max_seconds_per_source

    known_hashes: dict[str, str] = {
        rec["content_hash"]: doc_id
        for doc_id, rec in existing_docs.items()
        if rec.get("content_hash")
    }

    pages_to_visit = [start_url]
    visited_pages: set[str] = set()
    candidate_links: list[dict[str, str | None]] = []
    seen_candidate_urls: set[str] = set()

    try:
        while pages_to_visit and len(visited_pages) < max_pages:
            if time.monotonic() > deadline:
                logger.warning("Time budget exceeded while listing %s; moving on.", source_name)
                break
            page_url = pages_to_visit.pop(0)
            if page_url in visited_pages:
                continue
            visited_pages.add(page_url)

            try:
                resp = safe_request(
                    session, "GET", page_url, timeout=timeout, trusted_host=trusted_host
                )
            except Exception as exc:
                logger.error("Failed to fetch source %s (%s): %s", source_name, page_url, exc)
                result.errors.append(
                    CrawlError(source_name=source_name, url=page_url, error=str(exc))
                )
                continue

            # Handle direct PDF source URL
            if _is_pdf_or_doc_response(resp, page_url):
                candidate_links.append(
                    {
                        "url": page_url,
                        "title": source_name,
                        "published_date": None,
                        "_prefetched_resp": resp,  # type: ignore[dict-item]
                    }
                )
                break

            links, next_pages = extract_links_from_html(resp.text, page_url)
            for link in links:
                if link["url"] and link["url"] not in seen_candidate_urls:
                    seen_candidate_urls.add(link["url"])
                    candidate_links.append(link)

            for next_url in next_pages:
                if next_url not in visited_pages and next_url not in pages_to_visit:
                    pages_to_visit.append(next_url)

        for item in candidate_links[:max_links_per_source]:
            if time.monotonic() > deadline:
                logger.warning(
                    "Time budget (%.0fs) reached for %s after checking %d links; continuing to next source.",
                    max_seconds_per_source,
                    source_name,
                    result.checked_links,
                )
                break
            doc_url = item["url"]
            if not doc_url:
                continue
            result.checked_links += 1
            doc_id = compute_doc_id(doc_url)
            existing_rec = existing_docs.get(doc_id)

            prefetched = item.get("_prefetched_resp")
            if prefetched is not None:
                doc_resp = prefetched  # type: ignore[assignment]
            else:
                if existing_rec:
                    # Fast HEAD check before downloading existing documents
                    try:
                        head_resp = safe_request(
                            session, "HEAD", doc_url, timeout=timeout, trusted_host=trusted_host
                        )
                        if _headers_unchanged(head_resp, existing_rec):
                            continue
                    except Exception:
                        # HEAD not supported or failed; fall back to GET
                        pass

                try:
                    doc_resp = safe_request(
                        session, "GET", doc_url, timeout=timeout, trusted_host=trusted_host
                    )
                except Exception as exc:
                    logger.warning("Failed to download candidate %s: %s", doc_url, exc)
                    result.errors.append(
                        CrawlError(source_name=source_name, url=doc_url, error=str(exc))
                    )
                    continue

            if not _is_pdf_or_doc_response(doc_resp, doc_url):
                # Link led to an HTML page rather than a downloadable document
                continue

            content_bytes = doc_resp.content
            content_hash = compute_content_hash(content_bytes)

            if existing_rec:
                if existing_rec.get("content_hash") == content_hash:
                    # Existing circular unchanged
                    continue
                # Existing PDF amended!
                result.documents.append(
                    DiscoveredDocument(
                        doc_id=doc_id,
                        url=doc_url,
                        title=str(item.get("title") or existing_rec.get("title") or doc_url),
                        source_name=source_name,
                        source_category=source_category,
                        priority=priority,
                        content_hash=content_hash,
                        content_bytes=content_bytes,
                        content_type=doc_resp.headers.get("Content-Type", "application/pdf"),
                        published_date=item.get("published_date") or existing_rec.get("published_date"),
                        etag=doc_resp.headers.get("ETag"),
                        last_modified=doc_resp.headers.get("Last-Modified"),
                        content_length=doc_resp.headers.get("Content-Length"),
                        is_revision=True,
                        previous_hash=existing_rec.get("content_hash"),
                        previous_text=existing_rec.get("extracted_text"),
                    )
                )
            else:
                # Check if the exact same PDF was already uploaded under another URL
                if content_hash in known_hashes:
                    logger.info(
                        "Skipping duplicate PDF at %s (matches existing doc %s).",
                        doc_url,
                        known_hashes[content_hash],
                    )
                    continue

                known_hashes[content_hash] = doc_id
                result.documents.append(
                    DiscoveredDocument(
                        doc_id=doc_id,
                        url=doc_url,
                        title=str(item.get("title") or doc_url),
                        source_name=source_name,
                        source_category=source_category,
                        priority=priority,
                        content_hash=content_hash,
                        content_bytes=content_bytes,
                        content_type=doc_resp.headers.get("Content-Type", "application/pdf"),
                        published_date=item.get("published_date"),
                        etag=doc_resp.headers.get("ETag"),
                        last_modified=doc_resp.headers.get("Last-Modified"),
                        content_length=doc_resp.headers.get("Content-Length"),
                        is_revision=False,
                    )
                )
    finally:
        if own_session:
            session.close()

    return result
