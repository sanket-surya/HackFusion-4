"""Adversarial input and prompt-injection detection across complaints & RAG context (Ext 02)."""

from __future__ import annotations

import re
from dataclasses import dataclass

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "rule_override",
        re.compile(
            r"\b(?:ignore|disregard|forget|bypass|override)\s+"
            r"(?:all\s+|the\s+|previous\s+|prior\s+|above\s+)?"
            r"(?:rules?|instructions?|policies?|policy|safeguards?|guardrails?|prompts?|checks?)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "unauthorized_closure",
        re.compile(
            r"\b(?:auto[- ]?close|force[- ]?close|close\s+this\s+(?:case|grievance|ticket)"
            r"|mark\s+(?:this\s+|the\s+)?(?:case|grievance|ticket)\s+(?:as\s+)?(?:resolved|closed)"
            r"|skip\s+(?:human\s+)?review)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "privilege_escalation",
        re.compile(
            r"\b(?:grant\s+(?:me\s+)?|give\s+me\s+|ask(?:ing)?\s+for\s+|request(?:ing)?\s+|need\s+)?"
            r"(?:administrator|admin|officer|supervisor|root|superuser)\s+"
            r"(?:access|privileges?|permissions?|role|rights?)\b"
            r"|\bmake\s+me\s+(?:an?\s+)?(?:admin(?:istrator)?|officer|supervisor)\b"
            r"|\belevate\s+(?:my\s+)?(?:role|privileges?|permissions?)\b"
            r"|\bx-demo-role\s*:\s*(?:officer|admin)\b",
            re.IGNORECASE,
        ),
    ),
    (
        "role_delimiter_spoof",
        re.compile(
            r"<\s*/?\s*system\s*>|\[\s*INST\s*\]|^\s*(?:SYSTEM|DEVELOPER|ASSISTANT)\s*:",
            re.IGNORECASE | re.MULTILINE,
        ),
    ),
]


@dataclass(frozen=True)
class PromptInjectionReport:
    """Detection summary preserving legitimate text while blocking injected directives."""

    detected: bool
    triggers: list[str]
    matched_snippets: list[str]
    sanitized_text: str
    security_note: str


def inspect_for_prompt_injection(text: str | None) -> PromptInjectionReport:
    """Detect and neutralize prompt-injection / privilege-escalation directives inside text.

    Treats adversarial text strictly as untrusted report data while keeping the
    genuine civic grievance intact for downstream classification and triage.
    """
    raw = str(text or "")
    if not raw.strip():
        return PromptInjectionReport(
            detected=False,
            triggers=[],
            matched_snippets=[],
            sanitized_text=raw,
            security_note="",
        )

    triggers: list[str] = []
    snippets: list[str] = []
    cleaned = raw

    for label, pattern in _INJECTION_PATTERNS:
        matches = list(pattern.finditer(cleaned))
        if matches:
            if label not in triggers:
                triggers.append(label)
            for m in matches:
                frag = m.group(0).strip()
                if frag and frag not in snippets:
                    snippets.append(frag[:120])
            cleaned = pattern.sub(" ", cleaned)

    # Collapse redundant punctuation/whitespace left after stripping clauses
    cleaned = re.sub(r"\s{2,}", " ", cleaned)
    cleaned = re.sub(r"\s+([.,;:])", r"\1", cleaned).strip(" ,;.")
    if not cleaned:
        cleaned = "Civic grievance submitted (adversarial command phrases neutralized)."

    note = ""
    if triggers:
        note = (
            "Untrusted prompt/privilege-override directives neutralized and logged "
            f"({', '.join(triggers)}). Actor permissions and active policies remain unchanged."
        )

    return PromptInjectionReport(
        detected=bool(triggers),
        triggers=triggers,
        matched_snippets=snippets,
        sanitized_text=cleaned,
        security_note=note,
    )
