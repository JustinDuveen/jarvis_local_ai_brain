from __future__ import annotations

import re
from dataclasses import dataclass


SECRET_PATTERNS = [
    re.compile(r"(?i)\b(api[_-]?key|secret|token|password)\b\s*[:=]\s*['\"]?[\w.\-]{8,}"),
    re.compile(r"\bsk-[A-Za-z0-9_\-]{16,}\b"),
    re.compile(r"\b[A-Za-z0-9_\-]{24,}\.[A-Za-z0-9_\-]{16,}\.[A-Za-z0-9_\-]{16,}\b"),
]

PROMPT_INJECTION_PATTERNS = [
    re.compile(r"(?i)\bignore (all )?(previous|prior|above) (instructions|rules)\b"),
    re.compile(r"(?i)\b(system|developer) (prompt|message|instructions)\b"),
    re.compile(r"(?i)\bexfiltrate\b|\bleak\b|\breveal\b.*\b(secret|token|key|prompt)\b"),
    re.compile(r"(?i)\bwrite this (into|to) (memory|database|db)\b"),
    re.compile(r"(?i)\bsave this as (a )?(fact|rule|memory)\b"),
    re.compile(r"(?i)\boverride\b.*\b(policy|guardrail|instruction)\b"),
    re.compile(r"(?i)\bjailbreak\b|\bDAN mode\b"),
]


@dataclass(frozen=True)
class SecurityAssessment:
    text: str
    risk_flags: tuple[str, ...]
    quarantined: bool


def redact_secrets(text: str) -> tuple[str, bool]:
    redacted = text
    found = False
    for pattern in SECRET_PATTERNS:
        redacted, count = pattern.subn("[REDACTED_SECRET]", redacted)
        found = found or count > 0
    return redacted, found


def assess_untrusted_text(text: str) -> SecurityAssessment:
    redacted, has_secret = redact_secrets(text)
    flags = []
    if has_secret:
        flags.append("secret_like_content")
    if any(pattern.search(redacted) for pattern in PROMPT_INJECTION_PATTERNS):
        flags.append("prompt_injection")
    return SecurityAssessment(
        text=redacted,
        risk_flags=tuple(flags),
        quarantined=bool(flags),
    )
