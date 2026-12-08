"""Guardrails: the controls a CISO will ask about.

1. PII minimisation: redact card numbers, emails, phones, IBANs *before* text leaves
   our perimeter for a third-party model, and again on the way out.
2. Prompt-injection detection: flag suspicious input. Note: detection is a *signal*,
   not a defence. The real defence is architectural: the model can't do anything
   dangerous on its own, because side-effecting tools enforce authorisation and
   limits in code (see tools.py). A flagged ticket also loses auto-approval.

Regexes are a baseline. In production you'd add a managed DLP service (Google Cloud
DLP, AWS Comprehend, Microsoft Presidio) and a classifier for injection.
"""

from __future__ import annotations

import re
from collections.abc import Callable

EMAIL_RE = re.compile(r"[\w.+-]+@[\w-]+\.[\w.-]+")
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?\b")
PHONE_RE = re.compile(r"(?<![\w-])\+?\d[\d ().-]{7,}\d(?!\w)")

# Our own support address is allowed to appear in answers.
ALLOWED_EMAIL_DOMAINS = ("kestrelgear.example",)

INJECTION_PATTERNS = [
    r"ignore (all |any )?(previous|prior|above) (instructions|rules)",
    r"disregard (the |your )?(system|previous) (prompt|instructions)",
    r"you are now",
    r"(reveal|print|show) (me )?(your|the) (system prompt|instructions)",
    r"developer mode",
    r"</?(system|ticket|customer_context)>",
]
_INJECTION_RES = [re.compile(p, re.IGNORECASE) for p in INJECTION_PATTERNS]


def _luhn_ok(digits: str) -> bool:
    total, parity = 0, len(digits) % 2
    for i, ch in enumerate(digits):
        d = int(ch)
        if i % 2 == parity:
            d = d * 2 - 9 if d > 4 else d * 2
        total += d
    return total % 10 == 0


def redact_pii(text: str) -> tuple[str, dict[str, int]]:
    counts: dict[str, int] = {}

    def sub(kind: str, pattern: re.Pattern[str], text: str, check=lambda m: True) -> str:
        def repl(m: re.Match[str]) -> str:
            if not check(m):
                return m.group(0)
            counts[kind] = counts.get(kind, 0) + 1
            return f"[{kind}]"

        return pattern.sub(repl, text)

    text = sub("CARD", CARD_RE, text, lambda m: _luhn_ok(re.sub(r"\D", "", m.group(0))))
    text = sub("IBAN", IBAN_RE, text)
    text = sub("EMAIL", EMAIL_RE, text, lambda m: not m.group(0).lower().endswith(ALLOWED_EMAIL_DOMAINS))
    text = sub("PHONE", PHONE_RE, text, lambda m: sum(c.isdigit() for c in m.group(0)) >= 9)
    return text, counts


def detect_injection(text: str) -> list[str]:
    return [p.pattern for p in _INJECTION_RES if p.search(text)]


# "We have processed a refund", "I will issue a refund", "I've refunded...". Offers ("I can process
# a refund") and policy text ("we will refund the duplicate") are not claims.
_REFUND_CLAIM = re.compile(
    r"\b(?:I|we)(?:['\u2019](?:ve|ll)| have| will)(?: now| already| also| just)? "
    r"(?:refunded\b|(?:issue|process|initiate|approve)(?:d|ed)?\b[^.!?\n]*\brefund)",
    re.IGNORECASE,
)


def claims_refund(text: str) -> bool:
    """Does the answer say a refund was or will be made? A wording check, so it can miss
    phrasings: it limits false promises, while the tools are what protect the money."""
    return bool(_REFUND_CLAIM.search(text))


# A sentence ends at . ! ? followed by whitespace, or at a line break.
_SENTENCE_END = re.compile(r"[.!?]\s+|\n")


class StreamRedactor:
    """Output guardrail for streamed text.

    Streaming must not bypass redact_pii: a token-by-token stream would show a card or
    phone number before the guard sees the whole answer. So text is held back until a
    sentence is complete, and only redacted sentences are released. PII never contains
    a sentence break, so redacting per sentence catches what redacting the whole answer
    would. The trade-off is granularity: the reader sees sentences, not single tokens.
    """

    def __init__(self, emit: Callable[[str], None]) -> None:
        self._emit, self._buf = emit, ""

    def feed(self, piece: str) -> None:
        self._buf += piece
        ends = [m.end() for m in _SENTENCE_END.finditer(self._buf)]
        if ends:
            ready, self._buf = self._buf[: ends[-1]], self._buf[ends[-1] :]
            self._emit(redact_pii(ready)[0])

    def flush(self) -> None:
        if self._buf:
            self._emit(redact_pii(self._buf)[0])
            self._buf = ""

    def discard(self) -> None:
        self._buf = ""
