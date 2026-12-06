"""Enumerate every concrete /api/v1/ route from the URLconf so security sweeps cannot silently miss a new endpoint."""

import re

from django.urls import URLPattern, URLResolver
from django.urls.resolvers import RoutePattern

SAMPLE_UUID = "123e4567-e89b-42d3-a456-426614174000"
_SPECIAL = re.compile(r"[\\\[\]()?*+|{}]")


def _render(pattern) -> str | None:
    text = str(pattern)
    if isinstance(pattern, RoutePattern):
        text = re.sub(r"<uuid:\w+>", SAMPLE_UUID, text)
        return re.sub(r"<(?:\w+:)?\w+>", "x", text)
    text = text.removeprefix("^").removesuffix("$")
    text = re.sub(r"\(\?P<\w+>[^)]*\)", "x", text)
    text = text.replace("/?", "")  # optional trailing slash variants
    return None if _SPECIAL.search(text) else text


def _flatten(patterns, prefix=""):
    for entry in patterns:
        piece = _render(entry.pattern)
        if piece is None:
            continue
        if isinstance(entry, URLResolver):
            yield from _flatten(entry.url_patterns, prefix + piece)
        elif isinstance(entry, URLPattern):
            yield prefix + piece


def api_routes() -> list[str]:
    from config import api_v1

    return sorted({path for path in _flatten(api_v1.urlpatterns, "/api/v1/") if path != "/api/v1/"})


ALL_ROUTES = api_routes()
STAFF_ROUTES = [r for r in ALL_ROUTES if r.startswith("/api/v1/staff/")]
# Routes that are legitimately reachable without a session or CSRF token (provider-to-server, signature authenticated).
CSRF_EXEMPT_PREFIXES = ("/api/v1/webhooks/", "/api/v1/payments/callback/")
