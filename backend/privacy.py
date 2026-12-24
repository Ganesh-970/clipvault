"""Privacy analysis, sensitive-data detection, masking, and excluded-app checks.

Honesty note:
    Windows clipboard monitoring can inspect the clipboard exclusion format flag
    (ExcludeClipboardContentFromMonitorProcessing) and foreground/owner process
    name, plus heuristic text patterns. It CANNOT reliably identify every
    password input field across all applications or browsers.
"""

from __future__ import annotations

import re
from typing import Iterable

# Contextual OTP / verification code detection (avoids flagging plain years/IDs)
OTP_CONTEXT_RE = re.compile(
    r"\b(?:otp|one[\s-]?time(?:\s+password|\s+code)?|verification\s+code|security\s+code|"
    r"auth(?:entication)?\s+code|2fa|mfa|passcode|pin\s+code)\b[^\d\n]{0,24}(\d{4,8})\b",
    re.IGNORECASE,
)
OTP_TRAILING_RE = re.compile(
    r"\b(\d{4,8})\b[^\d\n]{0,20}\b(?:is\s+your\s+(?:otp|code|verification|passcode|pin)|"
    r"verification\s+code|one[\s-]?time\s+code)\b",
    re.IGNORECASE,
)

# Password assignments or labeled credentials
PASSWORD_RE = re.compile(
    r"(?:^|[\s,;{])(?:password|passwd|pwd|passphrase|db_pass|secret_key|client_secret)\s*[:=]\s*['\"]?([^\s'\",;]{4,})",
    re.IGNORECASE | re.MULTILINE,
)

# High-signal API keys / tokens / secrets
SECRET_TOKEN_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    ("private_key", re.compile(r"-----BEGIN\s+(?:(?:RSA|EC|OPENSSH|DSA|PGP|ENCRYPTED)\s+)?PRIVATE\s+KEY(?:\s+BLOCK)?-----")),
    ("api_key", re.compile(r"\b(?:sk-(?:proj-|live-|test-)?[A-Za-z0-9_\-]{20,})\b")),
    ("api_key", re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b")),
    ("api_key", re.compile(r"\b(?:AKIA|ASIA)[0-9A-Z]{16}\b")),
    ("api_key", re.compile(r"\bxox[baprs]-[A-Za-z0-9\-]{10,}\b")),
    ("api_key", re.compile(r"\bAIza[0-9A-Za-z_\-]{35}\b")),
    ("bearer_token", re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]{24,}=*\b", re.IGNORECASE)),
    ("jwt", re.compile(r"\beyJ[A-Za-z0-9_\-]{10,}\.eyJ[A-Za-z0-9_\-]{10,}\.[A-Za-z0-9_\-]{10,}\b")),
]

# Candidate payment card numbers (validated with Luhn checksum!)
CARD_CANDIDATE_RE = re.compile(r"(?<!\d)(?:\d[ -]?){13,19}(?!\d)")


def luhn_valid(digits: str) -> bool:
    """Return True if a digit string passes the Luhn payment-card checksum."""
    if not digits.isdigit() or not (13 <= len(digits) <= 19):
        return False
    total = 0
    reverse = digits[::-1]
    for i, ch in enumerate(reverse):
        n = int(ch)
        if i % 2 == 1:
            n *= 2
            if n > 9:
                n -= 9
        total += n
    return total % 10 == 0


def detect_sensitive_data(text: str) -> tuple[bool, list[str]]:
    """Return (is_sensitive, list_of_kinds) without logging or retaining raw matches."""
    if not text or not text.strip():
        return False, []

    kinds: list[str] = []
    seen: set[str] = set()

    def add(kind: str) -> None:
        if kind not in seen:
            seen.add(kind)
            kinds.append(kind)

    for kind, pattern in SECRET_TOKEN_PATTERNS:
        if pattern.search(text):
            add(kind)

    if PASSWORD_RE.search(text):
        add("password")

    if OTP_CONTEXT_RE.search(text) or OTP_TRAILING_RE.search(text):
        add("otp")

    # Also treat a standalone 6-digit numeric string ONLY with caution — do NOT mark generic numbers.
    # Instead only match explicit OTP phrasing above to minimize false positives.

    # Luhn credit card check
    for m in CARD_CANDIDATE_RE.finditer(text):
        digits = re.sub(r"[ -]", "", m.group(0))
        if luhn_valid(digits):
            add("credit_card")
            break

    return bool(kinds), kinds


def mask_sensitive_preview(text: str, kinds: Iterable[str]) -> str:
    """Produce a safe redacted preview string for UI cards when masking is enabled."""
    stripped = text.strip()
    kind_set = set(kinds)
    if "private_key" in kind_set:
        return "•••••••• [Private Key Hidden] ••••••••"
    if len(stripped) <= 8:
        return "•" * max(6, len(stripped))
    if "credit_card" in kind_set:
        digits = re.sub(r"\D", "", stripped)
        tail = digits[-4:] if len(digits) >= 4 else "••••"
        return f"•••• •••• •••• {tail}"
    return f"{stripped[:2]}{'•' * min(16, max(6, len(stripped) - 4))}{stripped[-2:]}"


def normalize_excluded_apps(apps: Iterable[str]) -> list[str]:
    """Normalize executable names/patterns for excluded-app matching."""
    seen: set[str] = set()
    out: list[str] = []
    for raw in apps:
        clean = str(raw).strip().lower()
        if clean and clean not in seen:
            seen.add(clean)
            out.append(clean[:120])
    return out


def is_app_excluded(
    exe_name: str,
    friendly_name: str,
    window_title: str,
    excluded_apps: Iterable[str],
) -> tuple[bool, str]:
    """Check whether a source application matches the user's excluded-app rules."""
    exe_l = (exe_name or "").strip().lower()
    friendly_l = (friendly_name or "").strip().lower()
    title_l = (window_title or "").strip().lower()

    for rule_raw in excluded_apps:
        rule = rule_raw.strip().lower()
        if not rule:
            continue
        stem = rule[:-4] if rule.endswith(".exe") else rule
        if exe_l and (exe_l == rule or exe_l == f"{stem}.exe"):
            return True, rule_raw
        if friendly_l and friendly_l == stem:
            return True, rule_raw
        if len(stem) >= 4 and exe_l and stem in exe_l:
            return True, rule_raw
        if len(stem) >= 5 and title_l and f"{stem}" in title_l:
            return True, rule_raw
    return False, ""
