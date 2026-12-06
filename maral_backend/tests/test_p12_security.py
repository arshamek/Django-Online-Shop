"""
Phase 12 security regression suite. These are CHECKS, not a certification: they prove the listed behaviours for the
listed routes and payloads. See docs/production/SECURITY.md for what was reviewed, what was not, and the open risks.

Sweeps are generated from the URLconf (tests/p12_routes.py) so a newly added endpoint is covered automatically.
Status: written in Phase 12, NOT executed in the authoring environment (see docs/testing/TEST_REPORT.md).
"""

import json

import pytest
from django.test import RequestFactory
from rest_framework.test import APIClient

from apps.catalog.models import Product
from apps.common import middleware
from apps.common.net import get_client_ip
from apps.payments.models import ProviderCallback
from apps.payments.providers.fake import sign
from tests.p12_routes import ALL_ROUTES, CSRF_EXEMPT_PREFIXES, STAFF_ROUTES
from tests.phase7_helpers import API, make_address, make_product, new_checkout, place_order, put_in_cart, setup_shop

pytestmark = pytest.mark.django_db


@pytest.fixture
def shop():
    setup_shop()


# ======================================================================================== authentication / authorization
def test_route_enumeration_found_the_api():
    """Guard for the sweeps below: an empty list would make every sweep pass vacuously."""
    assert len(ALL_ROUTES) > 100 and len(STAFF_ROUTES) > 40


@pytest.mark.parametrize("path", STAFF_ROUTES)
def test_staff_routes_reject_anonymous(path):
    response = APIClient().get(path)
    assert response.status_code in (401, 403), (path, response.status_code)


@pytest.mark.parametrize("path", STAFF_ROUTES)
def test_staff_routes_reject_ordinary_customers(path, make_user, login):
    response = login(make_user()).get(path)
    assert response.status_code == 403, (path, response.status_code)


@pytest.mark.parametrize("path", ALL_ROUTES)
def test_no_route_crashes_on_anonymous_get(path):
    """Garbage ids and missing state must produce a client error, never an unhandled 500."""
    response = APIClient(raise_request_exception=False).get(path)
    assert response.status_code < 500, (path, response.status_code)


def test_customer_private_responses_are_never_cacheable(make_user, login):
    """Everything that needs a session and answers 200 must say so: no shared cache may keep account data."""
    anon, customer = APIClient(), login(make_user())
    leaks = []
    for path in ALL_ROUTES:
        if path.startswith("/api/v1/staff/") or path.startswith(CSRF_EXEMPT_PREFIXES):
            continue
        if anon.get(path).status_code not in (401, 403):
            continue  # reachable anonymously => public by design (catalogue, shipping methods, ...)
        response = customer.get(path)
        directives = set(response.get("Cache-Control", "").replace(",", " ").split())
        if response.status_code == 200 and not ({"no-store", "private"} & directives):
            leaks.append(path)
    assert not leaks, f"private responses without Cache-Control private/no-store: {sorted(set(leaks))}"


# ======================================================================================== object-level authorization
def test_customer_cannot_read_or_change_another_customers_records(shop, make_user, login):
    owner_user, stranger_user = make_user(), make_user()
    owner, stranger = login(owner_user), login(stranger_user)
    address = make_address(owner_user)
    _, (variant,) = make_product({})
    line = put_in_cart(owner, variant, 2)["items"][0]["line_id"]
    checkout = new_checkout(owner, address)
    placed = place_order(owner, checkout, key="idor-1").json()
    payment_id = placed["payment"]["id"]

    # address
    assert stranger.get(f"{API}/me/addresses/{address.public_id}").status_code == 404
    assert stranger.patch(f"{API}/me/addresses/{address.public_id}", {"city": "X"}, format="json").status_code == 404
    assert stranger.delete(f"{API}/me/addresses/{address.public_id}").status_code == 404
    # checkout + payment
    assert stranger.get(f"{API}/checkout/{checkout['id']}").status_code == 404
    assert stranger.get(f"{API}/payments/{payment_id}").status_code == 404
    assert stranger.post(f"{API}/payments/{payment_id}/cancel", {}, format="json").status_code == 404
    assert stranger.get(f"{API}/orders/{placed['orders'][0]['id']}/payments").status_code == 404
    # cart line
    changed = stranger.patch(f"{API}/cart/items/{line}", {"quantity": 9}, format="json")
    assert changed.status_code in (404, 422) and changed.json()["error"]["code"] in ("line_not_found", "not_found")
    assert [i["quantity"] for i in owner.get(f"{API}/cart").json()["items"]] == [2]
    # the owner can still see everything (the 404s above are about ownership, not breakage)
    assert owner.get(f"{API}/payments/{payment_id}").status_code == 200


def test_client_cannot_escalate_privileges_through_the_profile_api(make_user, login):
    user = make_user()
    client = login(user)
    client.patch(f"{API}/me", {"is_staff": True, "is_superuser": True, "groups": [1], "email_verified": True}, format="json")
    user.refresh_from_db()
    assert not user.is_staff and not user.is_superuser and not user.groups.exists()


# ======================================================================================== CSRF
def _csrf_enforcing_client_without_token(login, user):
    client = login(user, csrf=True)
    client.defaults.pop("HTTP_X_CSRFTOKEN", None)  # session cookie stays, the header goes
    return client


@pytest.mark.parametrize("method", ["post", "put", "patch", "delete"])
def test_every_state_changing_route_enforces_csrf_for_a_logged_in_customer(method, make_user, login):
    client = _csrf_enforcing_client_without_token(login, make_user())
    processed = []
    for path in ALL_ROUTES:
        if path.startswith(CSRF_EXEMPT_PREFIXES):
            continue
        response = getattr(client, method)(path, data="{}", content_type="application/json")
        if response.status_code not in (401, 403, 404, 405):  # anything else means the handler ran without a token
            processed.append((path, response.status_code))
    assert not processed, f"{method.upper()} accepted without CSRF token: {processed}"


def test_every_staff_mutation_enforces_csrf_even_for_a_superuser(make_staff, login):
    client = _csrf_enforcing_client_without_token(login, make_staff(superuser=True))
    processed = []
    for path in STAFF_ROUTES:
        for method in ("post", "put", "patch", "delete"):
            response = getattr(client, method)(path, data="{}", content_type="application/json")
            if response.status_code not in (401, 403, 404, 405):
                processed.append((method, path, response.status_code))
    assert not processed, processed


def test_payment_webhook_does_not_depend_on_a_csrf_token_or_session():
    client = APIClient(enforce_csrf_checks=True)
    response = client.post(f"{API}/webhooks/payments/fake", data=b"{}", content_type="application/json", HTTP_X_SIGNATURE="bad")
    assert response.status_code == 400 and response.json() == {"status": "rejected"}  # 403 would mean CSRF blocked it


# ======================================================================================== webhooks
BODY = json.dumps({"event_id": "evt-sec-1", "provider_ref": "nope", "status": "captured", "amount_irr": "1"}).encode()


def _hook(body=BODY, signature=None, **extra):
    headers = {} if signature == "" else {"HTTP_X_SIGNATURE": signature or sign(body)}
    return APIClient().post(f"{API}/webhooks/payments/fake", data=body, content_type="application/json", **headers, **extra)


def test_webhook_rejects_missing_wrong_and_tampered_signatures():
    assert _hook(signature="").status_code == 400
    assert _hook(signature="0" * 64).status_code == 400
    signed = sign(BODY)
    assert _hook(body=BODY + b" ", signature=signed).status_code == 400  # body changed after signing
    assert ProviderCallback.objects.filter(outcome="rejected").count() >= 3  # rejected callbacks are recorded


def test_webhook_without_a_configured_secret_rejects_everything(settings):
    settings.PAYMENTS_FAKE_WEBHOOK_SECRET = ""
    assert _hook(signature="deadbeef").status_code == 400


def test_webhook_for_an_unknown_provider_is_a_clean_rejection():
    response = APIClient().post(f"{API}/webhooks/payments/does-not-exist", data=b"{}", content_type="application/json")
    assert response.status_code == 400


def test_webhook_with_an_overlong_provider_slug_cannot_overflow_the_receipt_column():
    """SQL Server errors (500) on string truncation where SQLite silently accepts: the slug is cut before it is stored."""
    response = APIClient(raise_request_exception=False).post(
        f"{API}/webhooks/payments/{'a' * 300}", data=b"{}", content_type="application/json"
    )
    assert response.status_code == 400
    assert len(ProviderCallback.objects.latest("id").provider) <= 30


@pytest.mark.parametrize(("proxies", "expected"), [(0, "10.0.0.9"), (1, "203.0.113.7")])
def test_webhook_receipt_records_the_real_sender_behind_the_proxy(settings, proxies, expected):
    settings.TRUSTED_PROXY_COUNT = proxies
    _hook(signature="0" * 64, REMOTE_ADDR="10.0.0.9", HTTP_X_FORWARDED_FOR="198.51.100.1, 203.0.113.7")
    assert ProviderCallback.objects.latest("id").remote_ip == expected


def test_a_malformed_forwarded_for_header_cannot_break_callback_processing(settings):
    settings.TRUSTED_PROXY_COUNT = 1
    response = _hook(signature="0" * 64, HTTP_X_FORWARDED_FOR="not-an-ip")
    assert response.status_code == 400 and ProviderCallback.objects.latest("id").remote_ip is None


def test_client_ip_cannot_be_spoofed_beyond_the_trusted_proxies(settings):
    request = RequestFactory().get("/", REMOTE_ADDR="10.0.0.1", HTTP_X_FORWARDED_FOR="6.6.6.6, 198.51.100.9")
    settings.TRUSTED_PROXY_COUNT = 0
    assert get_client_ip(request) == "10.0.0.1"  # header ignored entirely
    settings.TRUSTED_PROXY_COUNT = 1
    assert get_client_ip(request) == "198.51.100.9"  # the attacker-controlled first entry is never used


# ======================================================================================== injection / XSS
INJECTIONS = ["zzqq' OR 1=1 --", "zzqq'; DROP TABLE catalog_product; --", 'zzqq" OR ""="', "zzqq%' UNION SELECT 1,2 --", "zzqq\x00"]


@pytest.mark.parametrize("payload", INJECTIONS)
def test_sql_metacharacters_in_search_and_filters_are_inert(payload, demo_catalog):
    before = Product.objects.count()
    client = APIClient(raise_request_exception=False)
    search = client.get(f"{API}/products/search", {"q": payload})
    assert search.status_code in (200, 400, 422)
    if search.status_code == 200:
        assert search.json()["results"] == []  # every token must match: nothing is called "zzqq"
    for params in ({"brand": payload}, {"size": payload}, {"color": payload}, {"sort": payload}, {"category": payload}):
        assert client.get(f"{API}/products", params).status_code in (200, 400, 404, 422), params
    assert Product.objects.count() == before


def test_sql_metacharacters_in_paths_and_ids_are_inert(demo_catalog):
    client = APIClient(raise_request_exception=False)
    for path in ("/products/x'--", "/products/1;DROP TABLE x", "/orders/%27%20OR%201=1", "/brands/x%00"):
        assert client.get(f"{API}{path}").status_code in (400, 401, 403, 404), path


def test_error_pages_do_not_reflect_markup_and_are_json():
    response = APIClient().get(f"{API}/products/%3Cscript%3Ealert(1)%3C/script%3E")
    assert response.status_code == 404
    assert response["Content-Type"].startswith("application/json")
    assert b"<script>" not in response.content


def test_stored_markup_is_returned_as_inert_json_with_nosniff(make_user, login):
    client = login(make_user())
    payload = "<img src=x onerror=alert(1)>"
    created = client.post(
        f"{API}/me/addresses",
        {"recipient_name": payload, "phone": "+989121234567", "country": "IR", "province": "تهران", "city": "تهران",
         "address_line1": "x", "postal_code": "1234567890"},
        format="json",
    )  # fmt: skip
    listing = client.get(f"{API}/me/addresses")
    assert created.status_code in (201, 400)
    assert listing["Content-Type"].startswith("application/json")  # never text/html, so the browser will not render it
    assert listing["X-Content-Type-Options"] == "nosniff"


def test_security_headers_on_api_responses():
    response = APIClient().get(f"{API}/")
    assert response["X-Content-Type-Options"] == "nosniff"
    assert response["X-Frame-Options"] == "DENY"
    assert response["Referrer-Policy"] == "same-origin"
    assert response["Cross-Origin-Opener-Policy"] == "same-origin"


# ======================================================================================== CORS
@pytest.fixture
def cors(settings):
    settings.CORS_ALLOWED_ORIGINS = ["https://shop.example"]
    return settings


def test_cors_allows_only_the_configured_origin_with_credentials(cors):
    ok = APIClient().get(f"{API}/", HTTP_ORIGIN="https://shop.example")
    assert ok["Access-Control-Allow-Origin"] == "https://shop.example"
    assert ok["Access-Control-Allow-Credentials"] == "true"
    for origin in ("https://evil.example", "http://shop.example", "https://shop.example.evil.example", "null"):
        response = APIClient().get(f"{API}/", HTTP_ORIGIN=origin)
        assert "Access-Control-Allow-Origin" not in response, origin


def test_cors_preflight_is_denied_for_foreign_origins(cors):
    def preflight(origin):
        return APIClient().options(
            f"{API}/orders",
            HTTP_ORIGIN=origin,
            HTTP_ACCESS_CONTROL_REQUEST_METHOD="POST",
            HTTP_ACCESS_CONTROL_REQUEST_HEADERS="content-type,x-csrftoken,idempotency-key",
        )

    allowed = preflight("https://shop.example")
    assert allowed["Access-Control-Allow-Origin"] == "https://shop.example"
    assert "idempotency-key" in allowed["Access-Control-Allow-Headers"].lower()
    assert "Access-Control-Allow-Origin" not in preflight("https://evil.example")


# ======================================================================================== logging
class _Recorder:
    def __init__(self):
        self.events = []

    def _record(self, event, **kw):
        self.events.append((event, kw))

    debug = info = warning = error = _record


def test_access_log_never_contains_query_strings_bodies_or_credentials(monkeypatch, make_user):
    recorder = _Recorder()
    monkeypatch.setattr(middleware, "logger", recorder)
    user = make_user()
    client = APIClient()
    client.post(f"{API}/auth/login", {"identifier": user.email, "password": "Wrong-Password-1"}, format="json")
    client.get(f"{API}/products?q=secret-search-term&token=reset-token-123")
    assert recorder.events, "request logging produced nothing"
    flat = json.dumps(recorder.events, default=str)
    for secret in ("Wrong-Password-1", "reset-token-123", "secret-search-term", user.email):
        assert secret not in flat
    for _, kw in recorder.events:
        assert set(kw) <= {"method", "path", "status_code", "duration_ms", "user_id"}


def test_log_processor_redacts_credentials_at_any_depth():
    from apps.common.logging_config import redact_sensitive

    event = {
        "event": "x", "password": "p", "Authorization": "Bearer abcdefgh12345678", "api_key": "k",
        "payload": {"nested": {"session_id": "s", "csrf_token": "c", "card_number": "4111", "ok": "visible"}},
        "items": [{"otp": "123456"}],
    }  # fmt: skip
    out = redact_sensitive(None, "info", dict(event))
    flat = json.dumps(out)
    for leaked in ("abcdefgh12345678", '"p"', '"k"', "4111", "123456", '"s"', '"c"'):
        assert leaked not in flat
    assert out["payload"]["nested"]["ok"] == "visible"


# ======================================================================================== uploads
def test_avatar_with_markup_inside_an_image_header_or_a_traversal_name_is_not_trusted(make_user, login):
    from django.core.files.uploadedfile import SimpleUploadedFile

    client = login(make_user())
    polyglot = SimpleUploadedFile("a.png", b"\x89PNG\r\n\x1a\n<script>alert(1)</script>", content_type="image/png")
    assert client.put(f"{API}/me/avatar", {"avatar": polyglot}, format="multipart").status_code in (400, 415, 422)
    from tests.test_profile_addresses import png

    traversal = SimpleUploadedFile("../../../etc/evil.png", png((64, 64)), content_type="image/png")
    response = client.put(f"{API}/me/avatar", {"avatar": traversal}, format="multipart")
    if response.status_code == 200:  # accepted => the stored name must be server-generated, never client-chosen
        url = response.json()["profile"]["avatar_url"]
        assert ".." not in url and "evil" not in url


# ======================================================================================== secrets in the repository
def test_no_credentials_are_committed():
    import re
    from pathlib import Path

    root = Path(__file__).resolve().parents[2]
    skip_dirs = {"node_modules", ".git", ".venv", "venv", "__pycache__", "staticfiles", "media", "dist", ".output"}
    patterns = {
        "private key": re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----"),
        "aws access key": re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
        "api key literal": re.compile(r"\bsk-[A-Za-z0-9_-]{24,}\b"),
        "assigned secret": re.compile(
            r"""(?i)\b(secret|password|passwd|api[_-]?key|token)\w*\s*[:=]\s*["'][A-Za-z0-9+/=_\-]{24,}["']"""
        ),
    }
    found = []
    for path in root.rglob("*"):
        if not path.is_file() or skip_dirs & set(path.parts) or path.suffix in {".png", ".jpg", ".ico", ".webp", ".lock", ".json"}:
            continue
        if path.name == ".env" or (path.name.startswith(".env.") and path.name != ".env.example"):
            found.append((str(path.relative_to(root)), "real .env file present"))
            continue
        if "tests" in path.parts or path.name == "testing.py":
            continue  # synthetic values live here by design
        try:
            text = path.read_text(errors="ignore")
        except OSError:
            continue
        for label, pattern in patterns.items():
            if pattern.search(text):
                found.append((str(path.relative_to(root)), label))
    assert not found, found


def test_docker_build_context_excludes_every_env_file_at_any_depth():
    """`.env.*` alone only matches the context root: deploy/.env.prod would be COPY'd into the image."""
    from pathlib import Path

    lines = {line.strip() for line in (Path(__file__).resolve().parents[1] / ".dockerignore").read_text().splitlines()}
    assert {"**/.env", "**/.env.*", "deploy"} <= lines
    assert "!**/.env.example" in lines
