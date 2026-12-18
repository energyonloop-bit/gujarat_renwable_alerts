"""Conditional Gemini AI regulatory document analyzer and clause diff tracker."""

from __future__ import annotations

import json
import logging
import os
from dataclasses import dataclass, field
from typing import Any

logger = logging.getLogger(__name__)

VALID_CATEGORIES = (
    "Tariff",
    "Open Access",
    "Solar",
    "Wind",
    "Hybrid",
    "PPA",
    "Grid",
    "Compliance",
    "Tender",
    "General",
)

DEFAULT_GEMINI_MODEL = os.environ.get("GEMINI_MODEL", "gemini-2.5-flash")


@dataclass
class AnalysisResult:
    """Structured regulatory analysis output."""

    authority_and_doc_number: str
    publication_and_effective_dates: str
    category: str
    what_changed: str
    previous_vs_new_rule: str
    who_is_affected: str
    impact_solar_developers: str
    impact_wind_developers: str
    impact_open_access_consumers: str
    financial_implications: str
    compliance_deadlines: str
    recommended_action: str
    exact_page_references: str
    original_document_url: str
    clause_diff: str = ""
    ai_available: bool = True
    ai_error: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        """Serialize analysis result to a JSON-friendly dictionary."""
        return {
            "authority_and_doc_number": self.authority_and_doc_number,
            "publication_and_effective_dates": self.publication_and_effective_dates,
            "category": self.category,
            "what_changed": self.what_changed,
            "previous_vs_new_rule": self.previous_vs_new_rule,
            "who_is_affected": self.who_is_affected,
            "impact_solar_developers": self.impact_solar_developers,
            "impact_wind_developers": self.impact_wind_developers,
            "impact_open_access_consumers": self.impact_open_access_consumers,
            "financial_implications": self.financial_implications,
            "compliance_deadlines": self.compliance_deadlines,
            "recommended_action": self.recommended_action,
            "exact_page_references": self.exact_page_references,
            "original_document_url": self.original_document_url,
            "clause_diff": self.clause_diff,
            "ai_available": self.ai_available,
            "ai_error": self.ai_error,
        }


def _fallback_analysis(
    source_name: str,
    title: str,
    url: str,
    published_date: str | None,
    source_category: str,
    reason: str,
    needs_manual_review: bool = False,
) -> AnalysisResult:
    """Create a structured fallback analysis when AI is unavailable or doc is unreadable."""
    category = source_category if source_category in VALID_CATEGORIES else "General"
    if needs_manual_review:
        what_changed = (
            f"Document '{title}' was detected from {source_name}, but text could not be "
            f"extracted automatically ({reason}). Manual review is required."
        )
        action = "Open the original PDF link and review manually."
    else:
        what_changed = (
            f"New document '{title}' detected from {source_name}. "
            f"AI summary unavailable ({reason})."
        )
        action = "Review the original government document directly."

    return AnalysisResult(
        authority_and_doc_number=f"{source_name} (See original document)",
        publication_and_effective_dates=published_date or "As stated in the original notification",
        category=category,
        what_changed=what_changed,
        previous_vs_new_rule="Not analyzed (AI unavailable)",
        who_is_affected="Renewable energy developers, utilities, and open-access consumers in Gujarat",
        impact_solar_developers="See original document",
        impact_wind_developers="See original document",
        impact_open_access_consumers="See original document",
        financial_implications="Not specified (manual review required)",
        compliance_deadlines="See original document",
        recommended_action=action,
        exact_page_references="N/A",
        original_document_url=url,
        ai_available=False,
        ai_error=reason,
    )


def _build_prompt(
    source_name: str,
    title: str,
    url: str,
    published_date: str | None,
    text: str,
    is_revision: bool = False,
    previous_text: str | None = None,
) -> str:
    """Build the Gemini prompt enforcing strict grounding and structured JSON output."""
    revision_section = ""
    if is_revision and previous_text:
        revision_section = (
            "\n\n--- PREVIOUS VERSION TEXT (FOR CLAUSE COMPARISON) ---\n"
            f"{previous_text[:25000]}\n"
            "--- END PREVIOUS VERSION ---\n"
            "This document is an AMENDMENT/REVISION of a previously detected document. "
            "Compare the previous version and the new version and populate `clause_diff` "
            "with the exact clauses or numbers that changed."
        )

    return f"""You are a senior Indian renewable energy regulatory analyst specializing in Gujarat (GERC, GUVNL, GETCO, SLDC, GEDA, UGVCL/DGVCL/MGVCL/PGVCL) and Central (MNRE, CEA, MoP) electricity regulations.

Analyze the following regulatory document and return a single valid JSON object with the exact keys specified below.

STRICT RULES:
1. Distinguish explicit provisions in the text from your own interpretation (label interpretations clearly as "Interpretation:").
2. NEVER invent financial impacts, tariffs, penalties, or effective dates. If not explicitly stated in the text, write "Not specified in the document".
3. Cite exact page numbers using the `[Page N]` markers from the text.
4. `category` MUST be exactly one of: {", ".join(VALID_CATEGORIES)}.

METADATA:
- Authority/Source: {source_name}
- Link Title: {title}
- Detected Date: {published_date or "Unknown"}
- Document URL: {url}

REQUIRED JSON KEYS:
{{
  "authority_and_doc_number": "...",
  "publication_and_effective_dates": "...",
  "category": "...",
  "what_changed": "...",
  "previous_vs_new_rule": "...",
  "who_is_affected": "...",
  "impact_solar_developers": "...",
  "impact_wind_developers": "...",
  "impact_open_access_consumers": "...",
  "financial_implications": "...",
  "compliance_deadlines": "...",
  "recommended_action": "...",
  "exact_page_references": "...",
  "clause_diff": "..."
}}
{revision_section}

--- DOCUMENT TEXT ---
{text[:50000]}
--- END DOCUMENT TEXT ---
"""


def analyze_document(
    source_name: str,
    title: str,
    url: str,
    text: str,
    published_date: str | None = None,
    source_category: str = "General",
    needs_manual_review: bool = False,
    extraction_error: str | None = None,
    is_revision: bool = False,
    previous_text: str | None = None,
    api_key: str | None = None,
    client: Any | None = None,
) -> AnalysisResult:
    """Analyze a regulatory document using Gemini API, with graceful fallback."""
    if needs_manual_review or not text.strip():
        return _fallback_analysis(
            source_name=source_name,
            title=title,
            url=url,
            published_date=published_date,
            source_category=source_category,
            reason=extraction_error or "No extractable text",
            needs_manual_review=True,
        )

    resolved_key = api_key or os.environ.get("GEMINI_API_KEY", "").strip()
    if not resolved_key and client is None:
        return _fallback_analysis(
            source_name=source_name,
            title=title,
            url=url,
            published_date=published_date,
            source_category=source_category,
            reason="GEMINI_API_KEY not configured",
        )

    try:
        if client is None:
            from google import genai

            client = genai.Client(api_key=resolved_key)

        prompt = _build_prompt(
            source_name=source_name,
            title=title,
            url=url,
            published_date=published_date,
            text=text,
            is_revision=is_revision,
            previous_text=previous_text,
        )

        response = client.models.generate_content(
            model=DEFAULT_GEMINI_MODEL,
            contents=prompt,
            config={"response_mime_type": "application/json"},
        )
        raw_text = (response.text or "").strip()
        # Strip markdown fences if model included them despite response_mime_type
        if raw_text.startswith("```"):
            raw_text = raw_text.strip("`")
            if raw_text.lower().startswith("json"):
                raw_text = raw_text[4:].strip()

        parsed = json.loads(raw_text)
        category = parsed.get("category", source_category)
        if category not in VALID_CATEGORIES:
            category = "General"

        return AnalysisResult(
            authority_and_doc_number=str(
                parsed.get("authority_and_doc_number") or source_name
            ),
            publication_and_effective_dates=str(
                parsed.get("publication_and_effective_dates")
                or published_date
                or "Not specified in the document"
            ),
            category=category,
            what_changed=str(parsed.get("what_changed") or "See original document."),
            previous_vs_new_rule=str(
                parsed.get("previous_vs_new_rule") or "Not specified in the document"
            ),
            who_is_affected=str(
                parsed.get("who_is_affected") or "Not specified in the document"
            ),
            impact_solar_developers=str(
                parsed.get("impact_solar_developers") or "Not specified in the document"
            ),
            impact_wind_developers=str(
                parsed.get("impact_wind_developers") or "Not specified in the document"
            ),
            impact_open_access_consumers=str(
                parsed.get("impact_open_access_consumers") or "Not specified in the document"
            ),
            financial_implications=str(
                parsed.get("financial_implications") or "Not specified in the document"
            ),
            compliance_deadlines=str(
                parsed.get("compliance_deadlines") or "Not specified in the document"
            ),
            recommended_action=str(
                parsed.get("recommended_action") or "Review original document."
            ),
            exact_page_references=str(
                parsed.get("exact_page_references") or "Not specified"
            ),
            original_document_url=url,
            clause_diff=str(parsed.get("clause_diff") or ""),
            ai_available=True,
        )
    except Exception as exc:
        logger.warning("Gemini analysis failed for %s: %s", url, exc)
        return _fallback_analysis(
            source_name=source_name,
            title=title,
            url=url,
            published_date=published_date,
            source_category=source_category,
            reason=f"Gemini API error: {exc}",
        )
