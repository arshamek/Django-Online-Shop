"""
API contract chain:  storefront code  ->  docs/api/openapi.json  ->  the running Django backend.

* storefront -> openapi.json is checked by `src/test/api-contract.test.ts` (npm test).
* openapi.json -> backend is checked HERE: the committed contract must describe every operation the backend really
  serves (and nothing it no longer serves). Without this half, a backend change would pass both suites while the
  frontend silently called a stale contract.

Regenerate after an intentional API change:  npm run api:schema
Status: written in Phase 12, NOT executed in the authoring environment.
"""

import json
from pathlib import Path

import pytest
from drf_spectacular.generators import SchemaGenerator

pytestmark = [pytest.mark.contract, pytest.mark.django_db]
COMMITTED = Path(__file__).resolve().parents[2] / "docs" / "api" / "openapi.json"
METHODS = {"get", "post", "put", "patch", "delete"}


def _operations(schema):
    return {(path, method) for path, item in schema["paths"].items() for method in item if method in METHODS}


@pytest.fixture(scope="module")
def generated(django_db_blocker):
    with django_db_blocker.unblock():
        return json.loads(json.dumps(SchemaGenerator().get_schema(request=None, public=True), default=str))


def test_committed_contract_lists_exactly_the_operations_the_backend_serves(generated):
    committed = json.loads(COMMITTED.read_text())
    missing_from_doc = sorted(_operations(generated) - _operations(committed))
    stale_in_doc = sorted(_operations(committed) - _operations(generated))
    assert not missing_from_doc and not stale_in_doc, (
        "docs/api/openapi.json is out of date - run `npm run api:schema`.\n"
        f"served but undocumented: {missing_from_doc}\ndocumented but not served: {stale_in_doc}"
    )


def test_request_bodies_of_documented_operations_are_unchanged(generated):
    committed = json.loads(COMMITTED.read_text())

    def body_fields(schema, path, method):
        op = schema["paths"][path][method]
        content = op.get("requestBody", {}).get("content", {}).get("application/json", {}).get("schema", {})
        ref = content.get("$ref", "").rsplit("/", 1)[-1]
        return set((schema["components"]["schemas"].get(ref, {}) if ref else content).get("properties", {}))

    drift = []
    for path, method in sorted(_operations(generated) & _operations(committed)):
        if body_fields(generated, path, method) != body_fields(committed, path, method):
            drift.append(f"{method.upper()} {path}")
    assert not drift, f"request fields changed without regenerating the contract: {drift}"
