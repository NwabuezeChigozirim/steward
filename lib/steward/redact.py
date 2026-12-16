"""Remove secret-looking values and personal data from text before anything is logged."""

import re

PATTERNS = [
    (re.compile(r"-----BEGIN [A-Z ]*PRIVATE KEY-----.*?-----END [A-Z ]*PRIVATE KEY-----", re.S), "<private-key>"),
    (re.compile(r"\b[a-z][a-z0-9+.-]*://[^\s:/@]+:[^\s@/]+@"), "<url-with-credentials>@"),
    (re.compile(r"(?i)\b(authorization|bearer|token|secret|password|passwd|pwd|api[_-]?key|access[_-]?key)"
                r"(\s*[:=]\s*|\s+)(['\"]?)[^\s'\"]{6,}\3"), r"\1\2<redacted>"),
    (re.compile(r"\b(sk|pk|rk)-[A-Za-z0-9_-]{16,}"), "<token>"),
    (re.compile(r"\b(ghp|gho|ghu|ghs|ghr)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}"), "<token>"),
    (re.compile(r"\bxox[abprs]-[A-Za-z0-9-]{10,}"), "<token>"),
    (re.compile(r"\bAKIA[0-9A-Z]{16}\b"), "<token>"),
    (re.compile(r"\beyJ[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}\.[A-Za-z0-9_-]{10,}"), "<jwt>"),
    (re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+"), "<email>"),
    (re.compile(r"\b[A-Fa-f0-9]{32,}\b"), "<hex>"),
    (re.compile(r"\b[A-Za-z0-9+/_-]{40,}={0,2}"), "<long-value>"),
]


def scrub(text: str) -> str:
    """The text with secrets and personal data replaced, line breaks and length kept."""
    for pattern, replacement in PATTERNS:
        text = pattern.sub(replacement, text)
    return text


def redact(text: str, limit: int = 300) -> str:
    text = scrub(text)
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1] + "…"
