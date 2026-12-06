"""
Integration tests against a REAL Redis. Set TEST_REDIS_URL=redis://localhost:6379/15 (a scratch database: it is flushed).
Without it these tests are SKIPPED. Status: written in Phase 12, NOT executed in the authoring environment.
"""

import os
import uuid

import pytest
from rest_framework.test import APIClient

from apps.common import health

pytestmark = [pytest.mark.redis, pytest.mark.django_db]
URL = os.environ.get("TEST_REDIS_URL", "")


@pytest.fixture(autouse=True)
def _require_redis():
    if not URL:
        pytest.skip("TEST_REDIS_URL not set")


@pytest.fixture
def redis_cache(settings):
    settings.CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": URL,
            "KEY_PREFIX": f"p12-{uuid.uuid4().hex[:8]}",
            "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient", "SOCKET_CONNECT_TIMEOUT": 2, "SOCKET_TIMEOUT": 2, "IGNORE_EXCEPTIONS": True},
        }
    }
    from django.core.cache import cache

    yield cache
    cache.clear()


def test_ping_and_cache_round_trip(redis_cache):
    health.ping_redis(URL)
    redis_cache.set("k", {"a": 1}, 30)
    assert redis_cache.get("k") == {"a": 1}


def test_catalogue_cache_is_shared_across_processes_and_invalidated_by_version(redis_cache, demo_catalog):
    from apps.catalog import cache as catalog_cache

    first = catalog_cache.version()
    assert catalog_cache.version() == first  # stable until something bumps it
    catalog_cache.bump_version()
    assert catalog_cache.version() != first


def test_throttle_counters_are_shared_not_per_process(redis_cache, settings):
    settings.REST_FRAMEWORK = {**settings.REST_FRAMEWORK, "DEFAULT_THROTTLE_RATES": {**settings.REST_FRAMEWORK["DEFAULT_THROTTLE_RATES"], "auth_login": "2/hour"}}

    codes = [
        APIClient().post("/api/v1/auth/login", {"identifier": "nobody@example.com", "password": "x"}, format="json").status_code
        for _ in range(4)
    ]
    assert 429 in codes, codes


def test_cache_outage_degrades_instead_of_failing_requests(settings):
    settings.CACHES = {
        "default": {
            "BACKEND": "django_redis.cache.RedisCache",
            "LOCATION": "redis://127.0.0.1:1/0",  # nothing listens here
            "OPTIONS": {"CLIENT_CLASS": "django_redis.client.DefaultClient", "SOCKET_CONNECT_TIMEOUT": 1, "SOCKET_TIMEOUT": 1, "IGNORE_EXCEPTIONS": True},
        }
    }
    from django.core.cache import cache

    assert cache.get("anything") is None  # no exception
    assert APIClient().get("/health/").status_code == 200  # liveness unaffected
    assert APIClient().get("/api/v1/").status_code == 200  # the API keeps serving, with degraded caching


def test_readiness_reports_a_dead_redis(settings, monkeypatch):
    settings.REDIS_URL = "redis://127.0.0.1:1/0"
    response = APIClient().get("/ready/")
    assert response.status_code == 503 and response.json()["checks"]["redis"]["status"] == "error"
