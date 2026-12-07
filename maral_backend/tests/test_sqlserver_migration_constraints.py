"""Static guardrails for SQL Server filtered-index migration predicates.

SQL Server filtered indexes accept simple comparison predicates joined by AND.
Negated or OR-connected Q trees can generate invalid filtered-index SQL.
"""

from django.apps import apps
from django.db.models import Index, Q, UniqueConstraint


_ALLOWED_FILTER_LOOKUPS = {"exact", "gt", "gte", "lt", "lte", "in", "isnull"}


def _assert_simple_filter(condition, label):
    assert isinstance(condition, Q), f"{label} must use a Q condition"
    assert not condition.negated, f"{label} uses a negated predicate unsupported by SQL Server filtered indexes"
    assert condition.connector == Q.AND, f"{label} uses OR; SQL Server filtered indexes only support AND"

    for child in condition.children:
        if isinstance(child, Q):
            _assert_simple_filter(child, label)
            continue

        lookup, _value = child
        lookup_type = lookup.rsplit("__", 1)[-1] if "__" in lookup else "exact"
        assert lookup_type in _ALLOWED_FILTER_LOOKUPS, (
            f"{label} uses lookup {lookup!r}, which is not supported in a SQL Server filtered index"
        )


def test_filtered_unique_constraints_use_sql_server_compatible_conditions():
    checked = 0
    for model in apps.get_models():
        for constraint in model._meta.constraints:
            if isinstance(constraint, UniqueConstraint) and constraint.condition is not None:
                _assert_simple_filter(constraint.condition, f"{model._meta.label}.{constraint.name}")
                checked += 1

        for index in model._meta.indexes:
            if isinstance(index, Index) and index.condition is not None:
                _assert_simple_filter(index.condition, f"{model._meta.label}.{index.name}")
                checked += 1

    assert checked > 0, "Expected filtered unique constraints or indexes to validate"
