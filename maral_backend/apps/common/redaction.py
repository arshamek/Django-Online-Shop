"""
Recursive redaction of secrets (and, optionally, personal data) in structured values.

Used by the audit log (`audit.record`), the structured-log processor and the staff monitoring output. The key test is
deliberately broad: a false positive hides a harmless value, a false negative leaks a credential.
"""

import re
from typing import Any

REDACTED = "[REDACTED]"
MAX_DEPTH = 8

SENSITIVE_KEY = re.compile(
    r"(pass(word|wd)?|secret|token|authorization|cookie|api[_-]?key|otp|session|csrf|card|cvv|iban"
    r"|credential|private[_-]?key|signature|hash)",
    re.IGNORECASE,
)
# Personal data of customers / staff: removed from monitoring output, which never needs it.
PII_KEY = re.compile(
    r"(e[-_]?mail|phone|mobile|msisdn|address|postal|zip|national[_-]?id|first[_-]?name|last[_-]?name|full[_-]?name"
    r"|recipient|birth|ip[_-]?address|user[_-]?agent)",
    re.IGNORECASE,
)
_EMAIL = re.compile(r"[\w.+-]+@[\w-]+(\.[\w-]+)+")
_PHONE = re.compile(r"(?<!\w)\+\d[\d\s().-]{7,17}\d")
_BEARER = re.compile(r"(?i)\b(bearer|basic)\s+[A-Za-z0-9._~+/=-]{8,}")


def redact_text(value: str) -> str:
    """Mask e-mail addresses, phone numbers and bearer/basic credentials inside free text."""
    value = _BEARER.sub(lambda m: f"{m.group(1)} {REDACTED}", value)
    return _PHONE.sub("[PHONE]", _EMAIL.sub("[EMAIL]", value))


def redact_value(value: Any, *, pii: bool = False, _depth: int = 0) -> Any:
    """Return a copy of `value` with the values of sensitive keys masked, at any nesting depth."""
    if _depth >= MAX_DEPTH:
        return REDACTED  # refuse to walk arbitrarily deep structures: fail closed
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            name = str(key)
            if SENSITIVE_KEY.search(name) or (pii and PII_KEY.search(name)):
                out[key] = REDACTED
            else:
                out[key] = redact_value(item, pii=pii, _depth=_depth + 1)
        return out
    if isinstance(value, (list, tuple, set, frozenset)):
        return [redact_value(item, pii=pii, _depth=_depth + 1) for item in value]
    if pii and isinstance(value, str):
        return redact_text(value)
    return value
