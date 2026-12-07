"""The web-index adapter never fetches marketplace pages and must keep unverified fields unknown."""

import pytest
from django.test import override_settings

from apps.ai_assistant.constants import Availability, PriceStatus, ProviderStatus
from apps.ai_assistant.services.sources import web_index
from apps.ai_assistant.services.sources.base import SearchSpec


def test_search_is_disabled_without_a_server_side_brave_key():
    with override_settings(
        MARKETPLACE_SEARCH_SETTINGS={"provider": "brave", "api_key": "", "timeout_seconds": 8}
    ):
        products, report = web_index.search(SearchSpec(concept="sneakers"), code="trendyol", limit=6)

    assert products == []
    assert report.status == ProviderStatus.NOT_CONFIGURED
    assert report.searched is False
    assert "BRAVE_SEARCH_API_KEY" in report.detail


@pytest.mark.parametrize(
    ("source", "url", "expected"),
    [
        ("trendyol", "https://www.trendyol.com/brand/product-p-123", "https://www.trendyol.com/brand/product-p-123"),
        ("namshi", "https://www.namshi.com/uae-en/product/abc", "https://www.namshi.com/uae-en/product/abc"),
        ("trendyol", "http://www.trendyol.com/product", None),
        ("trendyol", "https://trendyol.com.evil.example/product", None),
        ("namshi", "https://evil.example/?next=namshi.com", None),
    ],
)
def test_result_links_are_https_and_locked_to_the_selected_marketplace(source, url, expected):
    assert web_index._safe_result_url(url, source) == expected


def test_web_index_products_never_guess_prices_stock_sizes_or_images():
    spec = SearchSpec(concept="sneakers", max_irr=50_000_000)
    candidate = web_index._candidate(
        "trendyol",
        {
            "title": "Men's running sneaker",
            "url": "https://www.trendyol.com/brand/product-p-123",
            "description": "Lightweight training shoe",
        },
        spec,
        1,
    )

    assert candidate is not None
    data = candidate.data
    assert data["kind"] == "web_search"
    assert data["prices"]["estimated_maral"].get("amount") is None
    assert data["prices"]["estimated_maral"]["status"] == PriceStatus.UNAVAILABLE
    assert data["availability"]["status"] == Availability.UNKNOWN
    assert data["variants"] == []
    assert data["images"] == []
    assert data["product_url"].startswith("https://www.trendyol.com/")


def test_successful_index_search_returns_only_selected_domain_links(monkeypatch):
    import json

    captured = {}

    class FakeResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self, size=-1):
            return json.dumps(
                {
                    "web": {
                        "results": [
                            {
                                "title": "Running sneaker",
                                "url": "https://www.trendyol.com/brand/product-p-123",
                                "description": "Training shoe",
                            },
                            {
                                "title": "Off-domain result",
                                "url": "https://example.com/product/1",
                                "description": "Should be filtered",
                            },
                        ]
                    }
                }
            ).encode("utf-8")

    def fake_urlopen(request, timeout):
        captured["url"] = request.full_url
        captured["headers"] = request.headers
        captured["timeout"] = timeout
        return FakeResponse()

    monkeypatch.setattr(web_index, "urlopen", fake_urlopen)
    with override_settings(
        MARKETPLACE_SEARCH_SETTINGS={"provider": "brave", "api_key": "test-key", "timeout_seconds": 8}
    ):
        products, report = web_index.search(SearchSpec(concept="sneakers"), code="trendyol", limit=6)

    assert len(products) == 1
    assert products[0].data["product_url"] == "https://www.trendyol.com/brand/product-p-123"
    assert report.status == ProviderStatus.AVAILABLE
    assert report.searched is True
    assert report.live_search == "search_index"
    assert "site%3Atrendyol.com" in captured["url"]
    assert {k.lower(): v for k, v in captured["headers"].items()}["x-subscription-token"] == "test-key"
    assert captured["timeout"] == 8
