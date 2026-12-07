"""Domain-restricted marketplace discovery through Brave's search index.

This module does NOT crawl Trendyol or Namshi pages. It queries Brave Search's API
for indexed links and short search snippets, then returns outbound links. Prices,
stock, sizes, images and delivery details are deliberately left unknown unless a
separate authorised source supplies them.
"""

import json
import logging
import re
import uuid
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode, urlsplit, urlunsplit
from urllib.request import Request, urlopen

from django.conf import settings

from ...constants import Availability, PriceStatus, ProviderStatus
from ...safety import clean_text, sanitize_untrusted
from .. import vocab
from .base import Candidate, SearchSpec, SourceReport

logger = logging.getLogger(__name__)

BRAVE_SEARCH_URL = "https://api.search.brave.com/res/v1/web/search"
SOURCE_HOSTS = {
    "trendyol": {"trendyol.com"},
    "namshi": {"namshi.com"},
}
SOURCE_NAMES = {"trendyol": "Trendyol", "namshi": "Namshi"}
MAX_RESPONSE_BYTES = 2 * 1024 * 1024


def _settings() -> dict:
    return getattr(settings, "MARKETPLACE_SEARCH_SETTINGS", {}) or {}


def _unique_terms(values, limit: int = 8) -> list[str]:
    seen: set[str] = set()
    unique: list[str] = []
    for value in values:
        # Keep user-derived refinements as plain words, never as search operators or extra site directives.
        cleaned = re.sub(r"[^A-Za-z0-9 -]", " ", str(value))
        cleaned = " ".join(cleaned.split())[:80]
        key = cleaned.casefold()
        if cleaned and key not in seen:
            seen.add(key)
            unique.append(cleaned)
        if len(unique) >= limit:
            break
    return unique


def _build_query(spec: SearchSpec, source: str) -> str:
    """Build a bounded site query; never send raw Persian chat text upstream."""
    domain = "trendyol.com" if source == "trendyol" else "namshi.com"
    concept_terms = []
    if spec.concept and spec.concept in vocab.CONCEPTS:
        concept_terms = _unique_terms(vocab.CONCEPTS[spec.concept].get("latin", ()), limit=6)

    refinements = _unique_terms(
        [b for b in spec.brands if b.isascii()]
        + [k for k in spec.keywords if k.isascii() and len(k) > 2],
        limit=6,
    )
    parts = [f"site:{domain}"]
    if concept_terms:
        # Synonyms are alternatives, not AND requirements: Turkish titles need not contain every English synonym.
        parts.append("(" + " OR ".join(concept_terms) + ")")
    parts.extend(refinements)
    if not concept_terms and not refinements:
        parts.append("fashion product")
    return " ".join(parts)[:600]


def _safe_result_url(value: str, source: str) -> str | None:
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower().rstrip(".")
        allowed = SOURCE_HOSTS[source]
        if (
            parts.scheme != "https"
            or not host
            or not any(host == domain or host.endswith("." + domain) for domain in allowed)
            or parts.username
            or parts.password
            or parts.port not in (None, 443)
        ):
            return None
        # Drop tracking query strings and fragments; keep only the canonical product path.
        return urlunsplit(("https", host, parts.path or "/", "", ""))
    except (TypeError, ValueError):
        return None


def _candidate(source: str, item: dict, spec: SearchSpec, ordinal: int) -> Candidate | None:
    url = _safe_result_url(item.get("url", ""), source)
    if not url:
        return None
    raw_title = clean_text(str(item.get("title") or ""), 200)
    title, flagged = sanitize_untrusted(raw_title, 160)
    if not title or flagged:
        return None
    raw_description = clean_text(str(item.get("description") or ""), 500)
    description, desc_flagged = sanitize_untrusted(raw_description, 300)
    if desc_flagged:
        description = ""
    public_id = uuid.uuid5(uuid.NAMESPACE_URL, url)
    data = {
        "ref": {"source": source, "id": str(public_id)},
        "id": str(public_id),
        "kind": "web_search",
        "source": {"code": source, "name": SOURCE_NAMES[source], "label": source},
        "title": title,
        "brand": None,
        "category": spec.concept or None,
        "description": description or None,
        "images": [],
        "images_note": "not_returned_by_search_index",
        "product_url": url,
        "maral": {"slug": None, "detail_api_path": None, "purchasable_in_cart": False},
        "identifier": {"external_id": None, "gtin": None},
        "prices": {
            "original": None,
            "estimated_maral": {
                "currency": "IRT",
                "status": PriceStatus.UNAVAILABLE,
                "provisional": False,
                "missing_costs": [],
            },
            "confirmed": None,
        },
        "availability": {
            "status": Availability.UNKNOWN,
            "last_known": None,
            "confidence": "none",
            "verified_at": None,
            "basis": "search_index_only",
            "note": "price_and_stock_not_verified_with_marketplace",
        },
        "sizes": [],
        "colors": [],
        "variants": [],
        "last_verified_at": None,
        "snapshot": None,
        "match": {"matched": ["search_index"], "unmet": ["price", "availability", "variants"]},
        "warnings": ["search_index_snippet_only", "price_and_stock_unverified"],
        "search_rank": ordinal,
    }
    return Candidate(data=data, source=source, kind="web_search", pk=ordinal, price_irr=None)


def search(spec: SearchSpec, *, code: str, limit: int) -> tuple[list[Candidate], SourceReport]:
    """Search one marketplace's indexed public URLs; never fetches a marketplace page."""
    cfg = _settings()
    report = SourceReport(
        source=code,
        status=ProviderStatus.NOT_CONFIGURED,
        detail="Marketplace web search is not configured.",
        mode="web_search_index",
        live_search_status=ProviderStatus.NOT_CONFIGURED,
    )
    if code not in SOURCE_HOSTS:
        report.status = ProviderStatus.UNSUPPORTED
        report.detail = "Unsupported marketplace source."
        report.live_search_status = ProviderStatus.UNSUPPORTED
        return [], report

    if str(cfg.get("provider", "brave")).lower() != "brave":
        report.status = ProviderStatus.UNSUPPORTED
        report.live_search_status = ProviderStatus.UNSUPPORTED
        report.detail = "Only the Brave Search index provider is currently supported."
        return [], report

    api_key = str(cfg.get("api_key") or "").strip()
    if not api_key:
        report.detail = "BRAVE_SEARCH_API_KEY is missing."
        return [], report

    query = _build_query(spec, code)
    params = urlencode(
        {
            "q": query[:600],
            "count": min(max(int(limit), 1), 20),
            "country": "ALL",
            "search_lang": "tr" if code == "trendyol" else "en",
            "safesearch": "moderate",
            "result_filter": "web",
        }
    )
    request = Request(
        f"{BRAVE_SEARCH_URL}?{params}",
        headers={
            "Accept": "application/json",
            "X-Subscription-Token": api_key,
            "User-Agent": "MaralOnlineShop/1.0 (marketplace search)",
        },
        method="GET",
    )
    timeout = int(cfg.get("timeout_seconds", 8))
    try:
        with urlopen(request, timeout=max(2, min(timeout, 20))) as response:
            payload = response.read(MAX_RESPONSE_BYTES + 1)
            if len(payload) > MAX_RESPONSE_BYTES:
                raise ValueError("Search provider response exceeded the size limit.")
        body = json.loads(payload.decode("utf-8"))
        if not isinstance(body, dict):
            raise ValueError("Search provider returned an invalid response object.")
        web_results = body.get("web") or {}
        if not isinstance(web_results, dict):
            raise ValueError("Search provider returned an invalid web-results object.")
        rows = web_results.get("results") or []
        if not isinstance(rows, list):
            raise ValueError("Search provider returned an invalid result list.")
    except HTTPError as exc:
        if exc.code == 429:
            status = ProviderStatus.RATE_LIMITED
            detail = "The marketplace search provider rate limit was reached."
        elif exc.code in (401, 403):
            status = ProviderStatus.AUTHORIZATION_REQUIRED
            detail = "BRAVE_SEARCH_API_KEY is invalid or the Brave Search subscription does not allow this request."
        else:
            status = ProviderStatus.TEMPORARILY_UNAVAILABLE
            detail = "The marketplace search provider could not complete the request."
        report.status = status
        report.live_search_status = status
        report.detail = detail
        logger.warning("Marketplace search provider HTTP error: source=%s status=%s", code, exc.code)
        return [], report
    except (URLError, TimeoutError, ValueError, UnicodeDecodeError, json.JSONDecodeError):
        report.status = ProviderStatus.TEMPORARILY_UNAVAILABLE
        report.live_search_status = ProviderStatus.TEMPORARILY_UNAVAILABLE
        report.detail = "Marketplace search provider is temporarily unavailable."
        logger.exception("Marketplace search failed for source=%s", code)
        return [], report

    candidates: list[Candidate] = []
    seen: set[str] = set()
    for row in rows:
        if not isinstance(row, dict):
            continue
        candidate = _candidate(code, row, spec, len(candidates) + 1)
        if candidate is None or candidate.data["product_url"] in seen:
            continue
        seen.add(candidate.data["product_url"])
        candidates.append(candidate)
        if len(candidates) >= limit:
            break

    report.status = ProviderStatus.AVAILABLE
    report.live_search = "search_index"
    report.live_search_status = ProviderStatus.AVAILABLE
    report.searched = True
    report.result_count = len(candidates)
    report.detail = (
        "Search-index results returned. Product links are from the marketplace; prices, stock, variants and images "
        "were not verified against the marketplace."
        if candidates
        else "The search provider completed successfully but returned no matching marketplace pages."
    )
    return candidates, report
