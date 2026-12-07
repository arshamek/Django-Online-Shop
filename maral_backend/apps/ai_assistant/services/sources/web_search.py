"""
Domain-restricted marketplace discovery through a search-index API.

This adapter queries Brave's index, not the retailer origin. It never fetches retailer
pages, executes page JavaScript, logs in, follows redirects, or bypasses bot controls.
Results are links/snippets only: price, stock, sizes and images remain unverified.
"""

import logging
import re
import uuid
from urllib.parse import urlencode, urlsplit, urlunsplit

from django.conf import settings

from apps.product_sources.providers.errors import (
    ProviderNotAuthorized,
    ProviderRateLimited,
    ProviderTimeout,
    ProviderUnavailable,
)
from apps.product_sources.providers.http import SafeHttpClient

from ...constants import Availability, PriceStatus, ProviderStatus
from .. import vocab
from .base import Candidate, SearchSpec, SourceReport

logger = logging.getLogger(__name__)

ENDPOINT = "https://api.search.brave.com/res/v1/web/search"
DOMAINS = {
    "trendyol": ("trendyol.com", "TR", "tr", "Trendyol"),
    "namshi": ("namshi.com", "AE", "en", "Namshi"),
}
RESULTS_PER_SOURCE_MAX = 8


def _terms(spec: SearchSpec) -> list[str]:
    terms: list[str] = []
    if spec.concept:
        concept = vocab.CONCEPTS.get(spec.concept, {})
        terms.extend(list(concept.get("latin", ()))[:3])
    terms.extend(spec.brands[:3])
    terms.extend(spec.keywords[:5])
    terms.extend(spec.uses[:2])
    terms.extend(spec.colors[:2])
    terms.extend(spec.sizes[:2])
    cleaned = []
    seen = set()
    for term in terms:
        value = re.sub(r"[^\w\s-]", " ", str(term), flags=re.UNICODE).strip()
        value = re.sub(r"\s+", " ", value)[:60]
        key = value.casefold()
        if len(value) > 1 and key not in seen:
            seen.add(key)
            cleaned.append(value)
    return cleaned[:8]


def _product_url(value: str, domain: str) -> str | None:
    try:
        parts = urlsplit(value)
        host = (parts.hostname or "").lower().rstrip(".")
        if parts.scheme != "https" or not host or parts.username or parts.password:
            return None
        if parts.port not in (None, 443):
            return None
        if host != domain and not host.endswith("." + domain):
            return None
        if len(value) > 1500:
            return None
        return urlunsplit(("https", parts.netloc, parts.path, parts.query, ""))
    except ValueError:
        return None


def _candidate(row: dict, *, code: str, source_name: str, domain: str, index: int) -> Candidate | None:
    url = _product_url(str(row.get("url") or ""), domain)
    title = re.sub(r"\\s+", " ", str(row.get("title") or "")).strip()[:200]
    # A search-index entry without a safe same-domain destination is not shown.
    if not url or not title:
        return None
    description = re.sub(r"\\s+", " ", str(row.get("description") or "")).strip()[:500]
    public_id = uuid.uuid5(uuid.NAMESPACE_URL, url)
    data = {
        "ref": {"source": code, "id": str(public_id)},
        "id": str(public_id),
        "kind": "web_search",
        "source": {"code": code, "name": source_name, "label": code},
        "title": title,
        "brand": None,
        "category": None,
        "description": description or None,
        "images": [],
        "images_note": "not_fetched_from_retailer",
        "product_url": url,
        "maral": {"slug": None, "detail_api_path": None, "purchasable_in_cart": False},
        "identifier": {"external_id": None, "gtin": None},
        "prices": {
            "original": None,
            "estimated_maral": {"status": PriceStatus.UNAVAILABLE},
            "confirmed": None,
        },
        "availability": {
            "status": Availability.UNKNOWN,
            "last_known": None,
            "confidence": "none",
            "verified_at": None,
            "basis": "search_index_only",
            "note": "price_and_stock_not_verified",
        },
        "sizes": [],
        "colors": [],
        "variants": [],
        "last_verified_at": None,
        "warnings": ["search_index_result", "price_not_verified", "stock_not_verified"],
        "match": {"matched": [], "unmet": []},
    }
    return Candidate(data=data, source=code, kind="web_search", pk=index, price_irr=None)


def search(spec: SearchSpec, *, code: str, limit: int, timeout: float = 12.0) -> tuple[list[Candidate], SourceReport]:
    domain, country, search_lang, source_name = DOMAINS[code]
    api_key = getattr(settings, "BRAVE_SEARCH_API_KEY", "")
    if not api_key:
        return [], SourceReport(
            source=code,
            status=ProviderStatus.NOT_CONFIGURED,
            detail="Set BRAVE_SEARCH_API_KEY to search indexed public pages. Direct retailer scraping is not enabled.",
            mode="search_index",
            searched=False,
        )

    terms = _terms(spec)
    if not terms:
        return [], SourceReport(
            source=code,
            status=ProviderStatus.UNSUPPORTED,
            detail="The request did not contain searchable product terms.",
            mode="search_index",
            searched=False,
        )

    query = f"site:{domain} " + " ".join(terms)
    params = urlencode(
        {
            "q": query[:580],
            "country": country,
            "search_lang": search_lang,
            "ui_lang": "fa-IR",
            "count": min(max(int(limit), 1), RESULTS_PER_SOURCE_MAX),
            "safesearch": "moderate",
        }
    )
    client = SafeHttpClient({"api.search.brave.com"}, timeout=timeout)
    try:
        payload = client.get_json(
            f"{ENDPOINT}?{params}",
            headers={"X-Subscription-Token": api_key},
        )
        rows = (payload.get("web") or {}).get("results") or []
        found: list[Candidate] = []
        seen: set[str] = set()
        for row in rows:
            if not isinstance(row, dict):
                continue
            candidate = _candidate(
                row, code=code, source_name=source_name, domain=domain, index=len(found) + 1
            )
            if candidate is None or candidate.data["product_url"] in seen:
                continue
            seen.add(candidate.data["product_url"])
            found.append(candidate)
            if len(found) >= min(max(int(limit), 1), RESULTS_PER_SOURCE_MAX):
                break
        return found, SourceReport(
            source=code,
            status=ProviderStatus.AVAILABLE,
            detail=(
                "Links were found through Brave's search index. Retailer pages were not crawled; "
                "price, stock, sizes and images must be verified on the product page."
            ),
            mode="search_index",
            searched=True,
            result_count=len(found),
            live_search="search_index",
            live_search_status=ProviderStatus.AVAILABLE,
        )
    except ProviderNotAuthorized:
        status = ProviderStatus.AUTHORIZATION_REQUIRED
        detail = "Brave Search rejected the API key."
    except ProviderRateLimited:
        status = ProviderStatus.RATE_LIMITED
        detail = "Brave Search rate limit reached."
    except (ProviderTimeout, ProviderUnavailable):
        status = ProviderStatus.TEMPORARILY_UNAVAILABLE
        detail = "Brave Search is temporarily unavailable."
    except Exception:  # noqa: BLE001 - a source failure must not break the other source
        logger.exception("AI marketplace search failed for %s", code)
        status = ProviderStatus.ERROR
        detail = "Marketplace search failed."
    return [], SourceReport(
        source=code,
        status=status,
        detail=detail,
        mode="search_index",
        searched=True,
        live_search="search_index",
        live_search_status=status,
    )
