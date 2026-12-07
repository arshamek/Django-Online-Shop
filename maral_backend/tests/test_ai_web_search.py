"""Domain-restricted search-index adapter tests. No retailer page is fetched in these tests."""

from urllib.parse import parse_qs, urlsplit

import pytest
from django.test import override_settings

from apps.ai_assistant.constants import Availability, PriceStatus, ProviderStatus
from apps.ai_assistant.services.sources import web_search
from apps.ai_assistant.services.sources.base import SearchSpec


def test_search_is_not_configured_without_brave_key(monkeypatch):
    def should_not_call(*args, **kwargs):
        raise AssertionError("network must not be called without a key")

    monkeypatch.setattr(web_search.SafeHttpClient, "get_json", should_not_call)
    with override_settings(BRAVE_SEARCH_API_KEY=""):
        products, report = web_search.search(SearchSpec(concept="sneakers"), code="trendyol", limit=5)

    assert products == []
    assert report.status == ProviderStatus.NOT_CONFIGURED
    assert report.searched is False


@pytest.mark.parametrize(
    ("code", "domain", "title"),
    [
        ("trendyol", "trendyol.com", "Nike Running Sneaker"),
        ("namshi", "namshi.com", "Adidas Daily Trainer"),
    ],
)
def test_search_returns_same_domain_indexed_links_without_inventing_product_facts(
    monkeypatch, code, domain, title
):
    calls = []

    def fake_get_json(self, url, headers):
        calls.append((url, headers))
        return {
            "web": {
                "results": [
                    {
                        "title": title,
                        "url": f"https://www.{domain}/brand/item-p-123456",
                        "description": "A result snippet from the search index.",
                    },
                    {
                        "title": "Off-domain item",
                        "url": "https://example.com/product/1",
                        "description": "Must be discarded.",
                    },
                    {
                        "title": "Insecure item",
                        "url": f"http://www.{domain}/product/2",
                        "description": "Must be discarded.",
                    },
                ]
            }
        }

    monkeypatch.setattr(web_search.SafeHttpClient, "get_json", fake_get_json)
    with override_settings(BRAVE_SEARCH_API_KEY="test-only-key"):
        products, report = web_search.search(SearchSpec(concept="sneakers"), code=code, limit=5)

    assert len(calls) == 1
    query = parse_qs(urlsplit(calls[0][0]).query)["q"][0]
    assert f"site:{domain}" in query
    assert calls[0][1]["X-Subscription-Token"] == "test-only-key"
    assert report.status == ProviderStatus.AVAILABLE
    assert report.mode == "search_index"
    assert len(products) == 1
    product = products[0].data
    assert product["title"] == title
    assert product["product_url"].startswith(f"https://www.{domain}/")
    assert product["prices"]["estimated_maral"]["status"] == PriceStatus.UNAVAILABLE
    assert product["prices"]["estimated_maral"]["amount"] is None
    assert product["availability"]["status"] == Availability.UNKNOWN
    assert product["images"] == []
    assert products[0].kind == "web_search"
