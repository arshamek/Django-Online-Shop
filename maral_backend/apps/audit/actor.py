"""
Who is performing the current change, for code paths that have no `request` at hand (model signals).

`acting_as(user)` is entered by Django Admin views that edit access (users, groups, permissions). Signal handlers read
`current_actor()` to attribute audit rows and to refuse access changes by anyone who is not a Super Admin.
"""

from contextlib import contextmanager
from contextvars import ContextVar

_actor: ContextVar = ContextVar("audit_actor", default=None)


def current_actor():
    return _actor.get()


@contextmanager
def acting_as(user):
    token = _actor.set(user)
    try:
        yield
    finally:
        _actor.reset(token)
