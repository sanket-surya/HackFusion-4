"""Event-driven, secure, idempotent email notification service for Sutra AI."""

from __future__ import annotations

import logging
import re
import smtplib
import ssl
import threading
import time
from collections import defaultdict, deque
from datetime import UTC, datetime
from email.message import EmailMessage
from email.utils import formataddr
from typing import Any
from uuid import uuid4

import httpx
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from backend.app.config import Settings, get_settings
from backend.app.db.models import (
    EmailNotification,
    Grievance,
    NotificationPreference,
    UserAccount,
)
from backend.app.db.session import get_session_factory, system_rls_context

logger = logging.getLogger(__name__)

_EMAIL_RE = re.compile(r"^[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,63}$")
_HEADER_CTRL_RE = re.compile(r"[\r\n\x00]+")
_SECRET_LEAK_RE = re.compile(
    r"(password|passwd|secret|bearer|token|api[_-]?key|re_[A-Za-z0-9_]+)\s*[:=]\s*\S+",
    re.IGNORECASE,
)

# Sliding-window per-recipient rate limiter (in-memory, zero Redis dependency)
_RATE_LOCK = threading.Lock()
_RECIPIENT_TIMESTAMPS: dict[str, deque[float]] = defaultdict(deque)

# Event categories for preference opt-out matching
_STATUS_EVENTS = frozenset({
    "GRIEVANCE_SUBMITTED",
    "DEPARTMENT_ASSIGNED",
    "STATUS_CHANGED",
    "INFO_REQUESTED",
    "GRIEVANCE_RESOLVED",
    "DISPUTE_SUBMITTED",
    "GRIEVANCE_REOPENED",
})
_ESCALATION_EVENTS = frozenset({
    "SLA_REMINDER",
    "GRIEVANCE_ESCALATED",
    "ESCALATION_ALERT",
    "ADMIN_CRITICAL_ESCALATION",
    "ADMIN_OPERATIONAL_ALERT",
})
_SENSITIVE_EVENTS = frozenset({
    "SENSITIVE_REVIEW_ALERT",
    "ADMIN_SENSITIVE_ALERT",
})

# Multilingual templates (en, hi, mr). Never include passwords, JWTs, or sensitive complaint bodies.
_TEMPLATES: dict[str, dict[str, tuple[str, str]]] = {
    "USER_REGISTERED": {
        "en": (
            "Welcome to Sutra AI",
            "Hello {name},\n\nYour Sutra AI citizen account has been created successfully. "
            "You can now submit grievances, chat with Sutra AI, and track updates securely.",
        ),
        "hi": (
            "सूत्र AI में आपका स्वागत है",
            "नमस्ते {name},\n\nआपका सूत्र AI नागरिक खाता सफलतापूर्वक बन गया है। "
            "अब आप सुरक्षित रूप से शिकायत दर्ज और ट्रैक कर सकते हैं।",
        ),
        "mr": (
            "सूत्र AI मध्ये आपले स्वागत आहे",
            "नमस्कार {name},\n\nतुमचे सूत्र AI नागरिक खाते यशस्वीरित्या तयार झाले आहे. "
            "तुम्ही आता सुरक्षितपणे तक्रारी नोंदवू आणि त्यांचा मागोवा घेऊ शकता.",
        ),
    },
    "GRIEVANCE_SUBMITTED": {
        "en": (
            "Grievance received · {grievance_id}",
            "Your grievance ({grievance_id}) has been recorded in Sutra AI.\n"
            "Department: {department}\nCurrent status: {status}",
        ),
        "hi": (
            "शिकायत प्राप्त हुई · {grievance_id}",
            "आपकी शिकायत ({grievance_id}) सूत्र AI में दर्ज कर ली गई है।\n"
            "विभाग: {department}\nवर्तमान स्थिति: {status}",
        ),
        "mr": (
            "तक्रार प्राप्त झाली · {grievance_id}",
            "तुमची तक्रार ({grievance_id}) सूत्र AI मध्ये नोंदवली गेली आहे।\n"
            "विभाग: {department}\nसध्याची स्थिती: {status}",
        ),
    },
    "DEPARTMENT_ASSIGNED": {
        "en": (
            "Department assigned · {grievance_id}",
            "Grievance {grievance_id} has been assigned to {department}.",
        ),
        "hi": (
            "विभाग आवंटित · {grievance_id}",
            "शिकायत {grievance_id} को {department} को सौंपा गया है।",
        ),
        "mr": (
            "विभाग नेमण्यात आला · {grievance_id}",
            "तक्रार {grievance_id} ही {department} कडे सोपवण्यात आली आहे.",
        ),
    },
    "STATUS_CHANGED": {
        "en": (
            "Status update · {grievance_id}",
            "The status of grievance {grievance_id} changed to: {status}.",
        ),
        "hi": (
            "स्थिति अपडेट · {grievance_id}",
            "शिकायत {grievance_id} की स्थिति बदलकर {status} हो गई है।",
        ),
        "mr": (
            "स्थिती अपडेट · {grievance_id}",
            "तक्रार {grievance_id} ची स्थिती बदलून {status} झाली आहे.",
        ),
    },
    "INFO_REQUESTED": {
        "en": (
            "Additional information requested · {grievance_id}",
            "An officer requested additional information for grievance {grievance_id}. "
            "Please sign in to Sutra AI to respond.",
        ),
        "hi": (
            "अतिरिक्त जानकारी आवश्यक · {grievance_id}",
            "अधिकारी ने शिकायत {grievance_id} के लिए अतिरिक्त जानकारी माँगी है। "
            "कृपया उत्तर देने के लिए सूत्र AI में लॉग इन करें।",
        ),
        "mr": (
            "अतिरिक्त माहिती आवश्यक · {grievance_id}",
            "अधिकाऱ्याने तक्रार {grievance_id} साठी अतिरिक्त माहिती मागवली आहे. "
            "कृपया सूत्र AI मध्ये लॉग इन करून प्रतिसाद द्या.",
        ),
    },
    "GRIEVANCE_RESOLVED": {
        "en": (
            "Grievance resolved · {grievance_id}",
            "Grievance {grievance_id} has been marked as {status}. "
            "Sign in to review the outcome or request reopening if the issue persists.",
        ),
        "hi": (
            "शिकायत का समाधान हुआ · {grievance_id}",
            "शिकायत {grievance_id} को {status} दर्ज किया गया है। "
            "समीक्षा करने या पुनः खोलने का अनुरोध करने के लिए लॉग इन करें।",
        ),
        "mr": (
            "तक्रारीचे निराकरण झाले · {grievance_id}",
            "तक्रार {grievance_id} चे निराकरण ({status}) झाले आहे. "
            "पडताळणी करण्यासाठी किंवा पुन्हा उघडण्याची विनंती करण्यासाठी लॉग इन करा.",
        ),
    },
    "DISPUTE_SUBMITTED": {
        "en": (
            "Dispute escalated for review · {grievance_id}",
            "Your dispute for grievance {grievance_id} has been escalated "
            "for human officer review.",
        ),
        "hi": (
            "आपत्ति समीक्षा हेतु भेजी गई · {grievance_id}",
            "शिकायत {grievance_id} पर आपकी आपत्ति मानवीय अधिकारी समीक्षा हेतु भेजी गई है।",
        ),
        "mr": (
            "आक्षेप पडताळणीसाठी पाठवला · {grievance_id}",
            "तक्रार {grievance_id} वरील तुमचा आक्षेप मानवी अधिकारी पडताळणीसाठी पाठवला आहे.",
        ),
    },
    "GRIEVANCE_REOPENED": {
        "en": (
            "Grievance reopened · {grievance_id}",
            "Grievance {grievance_id} has been reopened for senior officer review.",
        ),
        "hi": (
            "शिकायत पुनः खोली गई · {grievance_id}",
            "शिकायत {grievance_id} को वरिष्ठ अधिकारी समीक्षा हेतु पुनः खोला गया है।",
        ),
        "mr": (
            "तक्रार पुन्हा उघडण्यात आली · {grievance_id}",
            "तक्रार {grievance_id} वरिष्ठ अधिकारी पडताळणीसाठी पुन्हा उघडण्यात आली आहे.",
        ),
    },
    "GRIEVANCE_ESCALATED": {
        "en": (
            "Grievance escalated · {grievance_id}",
            "Grievance {grievance_id} has been escalated to a senior officer for attention.",
        ),
        "hi": (
            "शिकायत वरिष्ठ स्तर पर भेजी गई · {grievance_id}",
            "शिकायत {grievance_id} को वरिष्ठ अधिकारी के ध्यानार्थ भेजा गया है।",
        ),
        "mr": (
            "तक्रार वरिष्ठांकडे पाठवली · {grievance_id}",
            "तक्रार {grievance_id} वरिष्ठ अधिकाऱ्यांकडे पाठवण्यात आली आहे.",
        ),
    },
    "OFFICER_ASSIGNED": {
        "en": (
            "New grievance assigned · {grievance_id}",
            "Grievance {grievance_id} has been assigned to {department}. "
            "Sign in to Sutra AI Officer Portal to review.",
        ),
    },
    "OFFICER_REASSIGNED": {
        "en": (
            "Grievance reassigned · {grievance_id}",
            "Grievance {grievance_id} has been reassigned to {department}. "
            "Sign in to Sutra AI Officer Portal to review.",
        ),
    },
    "SLA_REMINDER": {
        "en": (
            "SLA reminder · {grievance_id}",
            "Grievance {grievance_id} SLA status escalated to {status}. "
            "Please review in Sutra AI Officer Portal.",
        ),
    },
    "WORK_ORDER_CREATED": {
        "en": (
            "Work order created · {grievance_id}",
            "A work order was created for grievance {grievance_id} under {department}.",
        ),
    },
    "REVIEW_REQUESTED": {
        "en": (
            "Human review required · {grievance_id}",
            "Grievance {grievance_id} requires officer review in Sutra AI.",
        ),
    },
    "ESCALATION_ALERT": {
        "en": (
            "Escalation alert · {grievance_id}",
            "Grievance {grievance_id} has been escalated. Review in Sutra AI Officer Portal.",
        ),
    },
    "SENSITIVE_REVIEW_ALERT": {
        "en": (
            "Confidential review required · {grievance_id}",
            "A protected grievance ({grievance_id}) requires authorized human review. "
            "Details are omitted from email for privacy. Sign in to Sutra AI to review.",
        ),
    },
    "ADMIN_CRITICAL_ESCALATION": {
        "en": (
            "Admin escalation alert · {grievance_id}",
            "Grievance {grievance_id} triggered a critical escalation ({status}). "
            "Review in Sutra AI Admin Console.",
        ),
    },
    "ADMIN_SENSITIVE_ALERT": {
        "en": (
            "Admin confidential review alert · {grievance_id}",
            "A protected grievance ({grievance_id}) entered the restricted review queue. "
            "No citizen text is included in email notifications.",
        ),
    },
    "ADMIN_OPERATIONAL_ALERT": {
        "en": (
            "Sutra AI operational alert",
            "An operational event requires administrator review: {status}.",
        ),
    },
    "ADMIN_SYSTEM_FAILURE": {
        "en": (
            "Sutra AI system alert",
            "A system-level notification was logged ({status}). Check server health logs.",
        ),
    },
}


def validate_email_address(raw: str) -> str:
    """Validate recipient email and block CR/LF header injection."""
    clean = (raw or "").strip().lower()
    if not clean or _HEADER_CTRL_RE.search(raw or ""):
        raise ValueError("Invalid email address or forbidden control characters.")
    if not _EMAIL_RE.match(clean):
        raise ValueError(f"Invalid email address format: {clean[:64]}")
    return clean


def sanitize_header(value: str, *, max_len: int = 200) -> str:
    """Strip CR/LF/NUL characters from any email header value."""
    return _HEADER_CTRL_RE.sub(" ", str(value or "")).strip()[:max_len]


def redact_error(raw: object) -> str:
    """Safely redact secrets/tokens before persisting email failure reasons."""
    msg = str(raw or "Delivery failed")
    msg = _SECRET_LEAK_RE.sub(r"\1=[REDACTED]", msg)
    msg = _HEADER_CTRL_RE.sub(" ", msg).strip()
    return msg[:400]


def _check_rate_limit(recipient: str, *, limit_per_minute: int) -> bool:
    now = time.monotonic()
    cutoff = now - 60.0
    with _RATE_LOCK:
        bucket = _RECIPIENT_TIMESTAMPS[recipient]
        while bucket and bucket[0] < cutoff:
            bucket.popleft()
        if len(bucket) >= max(limit_per_minute, 1):
            return False
        bucket.append(now)
    return True


def reset_rate_limiter() -> None:
    """Clear in-memory email rate-limiter state (used by automated tests)."""
    with _RATE_LOCK:
        _RECIPIENT_TIMESTAMPS.clear()


def render_email_template(
    event_type: str,
    *,
    language: str = "en",
    is_sensitive: bool = False,
    grievance_id: str | None = None,
    name: str = "Citizen",
    department: str = "Assigned Department",
    status: str = "UPDATED",
    details: dict[str, str] | None = None,
) -> tuple[str, str]:
    """Render safe localized (subject, body) without leaking sensitive complaint content."""
    effective_event = event_type.strip().upper()
    if is_sensitive and effective_event not in {
        "USER_REGISTERED",
        "SENSITIVE_REVIEW_ALERT",
        "ADMIN_SENSITIVE_ALERT",
    }:
        effective_event = "SENSITIVE_REVIEW_ALERT"

    lang_key = (language or "en").strip().lower()[:2]
    lang_map = _TEMPLATES.get(effective_event) or _TEMPLATES["STATUS_CHANGED"]
    subj_tpl, body_tpl = lang_map.get(lang_key) or lang_map["en"]
    ctx = {
        "name": sanitize_header(name, max_len=80),
        "grievance_id": sanitize_header(grievance_id or "N/A", max_len=40),
        "department": sanitize_header(department, max_len=120),
        "status": sanitize_header(status, max_len=64),
    }
    subject = sanitize_header(subj_tpl.format(**ctx), max_len=240)
    body = body_tpl.format(**ctx)

    # Append rich, non-PII summary metadata for non-sensitive grievance emails only.
    if (
        not is_sensitive
        and effective_event
        not in {"USER_REGISTERED", "ADMIN_OPERATIONAL_ALERT", "ADMIN_SYSTEM_FAILURE"}
        and details
    ):
        labels = {
            "en": (
                "Grievance Summary",
                {
                    "category": "Category",
                    "priority": "Priority",
                    "sla_due": "SLA Target",
                    "location": "Area / Taluka",
                    "policy_decision": "Routing Decision",
                    "submitted_on": "Submitted On",
                },
                "Track live status anytime in Sutra AI using your reference ID.",
                "— Sutra AI Grievance Redressal Service (automated notification, do not reply)",
            ),
            "hi": (
                "शिकायत सारांश",
                {
                    "category": "श्रेणी",
                    "priority": "प्राथमिकता",
                    "sla_due": "SLA समयसीमा",
                    "location": "क्षेत्र / तालुका",
                    "policy_decision": "रूटिंग निर्णय",
                    "submitted_on": "दर्ज तिथि",
                },
                "अपनी संदर्भ आईडी से सूत्र AI में कभी भी लाइव स्थिति देखें।",
                "— सूत्र AI शिकायत निवारण सेवा (स्वचालित सूचना, कृपया उत्तर न दें)",
            ),
            "mr": (
                "तक्रार सारांश",
                {
                    "category": "प्रकार",
                    "priority": "प्राधान्य",
                    "sla_due": "SLA मुदत",
                    "location": "भाग / तालुका",
                    "policy_decision": "रूटिंग निर्णय",
                    "submitted_on": "नोंदणी दिनांक",
                },
                "तुमच्या संदर्भ आयडीने सूत्र AI मध्ये केव्हाही थेट स्थिती पहा.",
                "— सूत्र AI तक्रार निवारण सेवा (स्वयंचलित सूचना, कृपया उत्तर देऊ नका)",
            ),
        }
        heading, field_labels, track_line, footer = labels.get(lang_key, labels["en"])
        lines: list[str] = []
        for key in (
            "category",
            "priority",
            "sla_due",
            "location",
            "policy_decision",
            "submitted_on",
        ):
            val = sanitize_header(details.get(key, ""), max_len=160)
            if val:
                lines.append(f"- {field_labels[key]}: {val}")
        if lines:
            body = f"{body}\n\n{heading}:\n" + "\n".join(lines) + f"\n\n{track_line}\n{footer}"
    elif is_sensitive:
        body = (
            f"{body}\n\n"
            "For privacy and safety, category, location, and description are withheld from email."
        )

    return subject, body


def _send_via_smtp(
    *,
    to_email: str,
    subject: str,
    body: str,
    settings: Settings,
) -> None:
    msg = EmailMessage()
    msg["From"] = formataddr((
        sanitize_header(settings.email_from_name, max_len=100),
        validate_email_address(settings.email_from),
    ))
    msg["To"] = to_email
    msg["Subject"] = sanitize_header(subject, max_len=240)
    msg.set_content(body, charset="utf-8")

    host = settings.smtp_host.strip()
    port = int(settings.smtp_port)
    timeout = 10.0
    if port == 465:
        context = ssl.create_default_context()
        with smtplib.SMTP_SSL(host, port, timeout=timeout, context=context) as server:
            if settings.smtp_username.strip():
                server.login(settings.smtp_username.strip(), settings.smtp_password)
            server.send_message(msg)
    else:
        with smtplib.SMTP(host, port, timeout=timeout) as server:
            if settings.smtp_use_tls:
                server.starttls(context=ssl.create_default_context())
            if settings.smtp_username.strip():
                server.login(settings.smtp_username.strip(), settings.smtp_password)
            server.send_message(msg)


def _send_via_resend(
    *,
    to_email: str,
    subject: str,
    body: str,
    settings: Settings,
) -> None:
    sender_name = sanitize_header(settings.email_from_name, max_len=80)
    sender_email = validate_email_address(settings.email_from)
    from_addr = f"{sender_name} <{sender_email}>"
    resp = httpx.post(
        "https://api.resend.com/emails",
        headers={"Authorization": f"Bearer {settings.resend_api_key.strip()}"},
        json={
            "from": from_addr,
            "to": [to_email],
            "subject": sanitize_header(subject),
            "text": body,
        },
        timeout=10.0,
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Resend API returned HTTP {resp.status_code}")


def send_email_via_provider(
    *,
    to_email: str,
    subject: str,
    body: str,
    settings: Settings,
) -> tuple[str, str | None]:
    """Dispatch email through configured provider returning (status, error_or_none)."""
    mode = settings.active_email_mode
    if mode == "disabled":
        return "SKIPPED", "Email provider disabled (EMAIL_PROVIDER=disabled)."
    if mode == "console":
        domain = to_email.split("@", 1)[-1]
        logger.info("EMAIL[console] domain=%s subject=%s", domain, sanitize_header(subject))
        return "SENT", None
    if mode == "smtp":
        _send_via_smtp(to_email=to_email, subject=subject, body=body, settings=settings)
        return "SENT", None
    if mode == "resend":
        _send_via_resend(to_email=to_email, subject=subject, body=body, settings=settings)
        return "SENT", None
    return "SKIPPED", f"Unsupported provider mode: {mode}"


def get_or_create_preferences(db: Session, user_id: str) -> NotificationPreference:
    """Return user's notification preferences, defaulting cleanly without error."""
    pref = db.get(NotificationPreference, user_id)
    if pref is None:
        pref = NotificationPreference(
            user_id=user_id,
            email_enabled=True,
            status_updates=True,
            sla_and_escalations=True,
            language="en",
        )
        db.add(pref)
        db.commit()
        db.refresh(pref)
    return pref


def _allowed_by_preferences(
    db: Session, user_id: str | None, event_type: str
) -> tuple[bool, str]:
    if not user_id:
        return True, "en"
    pref = db.get(NotificationPreference, user_id)
    if pref is None:
        return True, "en"
    lang = pref.language or "en"
    if event_type in {"USER_REGISTERED"}:
        return True, lang
    if not pref.email_enabled:
        return False, lang
    if event_type in _STATUS_EVENTS and not pref.status_updates:
        return False, lang
    if event_type in _ESCALATION_EVENTS and not pref.sla_and_escalations:
        return False, lang
    return True, lang


def _deliver_notification_record(
    *,
    notif_id: str,
    to_email: str,
    subject: str,
    body: str,
    session_factory: sessionmaker[Session],
    settings: Settings,
) -> None:
    """Execute bounded retries and update delivery metadata safely."""
    max_attempts = max(int(settings.email_max_retries), 1)
    status = "FAILED"
    last_error: str | None = None
    attempts = 0

    for attempt in range(1, max_attempts + 1):
        attempts = attempt
        try:
            status, last_error = send_email_via_provider(
                to_email=to_email,
                subject=subject,
                body=body,
                settings=settings,
            )
            if status in {"SENT", "SKIPPED"}:
                break
        except Exception as exc:
            last_error = redact_error(exc)
            status = "FAILED"
            if attempt < max_attempts:
                time.sleep(min(0.25 * (2 ** (attempt - 1)), 2.0))

    with session_factory() as db, system_rls_context(db):
        row = db.get(EmailNotification, notif_id)
        if row is not None:
            row.delivery_status = status
            row.attempt_count = (row.attempt_count or 0) + attempts
            row.last_attempted_at = datetime.now(UTC)
            row.last_error = last_error
            row.provider = settings.active_email_mode
            if status == "SENT":
                row.sent_at = datetime.now(UTC)
            db.commit()


def enqueue_email(
    *,
    recipient_email: str,
    event_type: str,
    idempotency_key: str,
    recipient_user_id: str | None = None,
    recipient_role: str = "citizen",
    grievance_id: str | None = None,
    language: str = "en",
    is_sensitive: bool = False,
    name: str = "Citizen",
    department: str = "Assigned Department",
    status: str = "UPDATED",
    details: dict[str, str] | None = None,
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
    sync: bool = False,
) -> dict[str, Any]:
    """Persist an idempotent EmailNotification row and dispatch after transaction commit."""
    cfg = settings or get_settings()
    factory = session_factory or get_session_factory(cfg)

    try:
        clean_email = validate_email_address(recipient_email)
    except ValueError as exc:
        logger.warning("Rejected invalid email recipient for event=%s: %s", event_type, exc)
        return {"delivery_status": "FAILED", "error": redact_error(exc), "duplicate": False}

    ev = event_type.strip().upper()
    if is_sensitive and recipient_role == "officer_basic":
        return {
            "delivery_status": "SKIPPED",
            "error": "Sensitive alert restricted.",
            "duplicate": False,
        }

    with factory() as db, system_rls_context(db):
        existing = db.scalars(
            select(EmailNotification).where(
                EmailNotification.idempotency_key == idempotency_key
            )
        ).first()
        if existing is not None:
            return {
                "id": existing.id,
                "delivery_status": existing.delivery_status,
                "duplicate": True,
            }

        allowed, pref_lang = _allowed_by_preferences(db, recipient_user_id, ev)
        eff_lang = language if language in {"en", "hi", "mr"} else pref_lang
        subject, body = render_email_template(
            ev,
            language=eff_lang,
            is_sensitive=is_sensitive,
            grievance_id=grievance_id,
            name=name,
            department=department,
            status=status,
            details=details,
        )

        if not allowed:
            row = EmailNotification(
                id=f"EML-{uuid4().hex[:12].upper()}",
                idempotency_key=idempotency_key,
                recipient_email=clean_email,
                recipient_user_id=recipient_user_id,
                recipient_role=recipient_role,
                event_type=ev,
                grievance_id=grievance_id,
                language=eff_lang,
                subject=subject,
                is_sensitive=is_sensitive,
                provider=cfg.active_email_mode,
                delivery_status="SKIPPED",
                attempt_count=0,
                last_error="Skipped due to user notification preferences.",
            )
            db.add(row)
            db.commit()
            return {"id": row.id, "delivery_status": "SKIPPED", "duplicate": False}

        if not _check_rate_limit(clean_email, limit_per_minute=cfg.email_rate_limit_per_minute):
            row = EmailNotification(
                id=f"EML-{uuid4().hex[:12].upper()}",
                idempotency_key=idempotency_key,
                recipient_email=clean_email,
                recipient_user_id=recipient_user_id,
                recipient_role=recipient_role,
                event_type=ev,
                grievance_id=grievance_id,
                language=eff_lang,
                subject=subject,
                is_sensitive=is_sensitive,
                provider=cfg.active_email_mode,
                delivery_status="FAILED",
                attempt_count=0,
                last_error="Rate limit exceeded for recipient.",
            )
            db.add(row)
            db.commit()
            return {"id": row.id, "delivery_status": "FAILED", "duplicate": False}

        row = EmailNotification(
            id=f"EML-{uuid4().hex[:12].upper()}",
            idempotency_key=idempotency_key,
            recipient_email=clean_email,
            recipient_user_id=recipient_user_id,
            recipient_role=recipient_role,
            event_type=ev,
            grievance_id=grievance_id,
            language=eff_lang,
            subject=subject,
            is_sensitive=is_sensitive,
            provider=cfg.active_email_mode,
            delivery_status="PENDING",
            attempt_count=0,
        )
        db.add(row)
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            return {"delivery_status": "SKIPPED", "duplicate": True}
        notif_id = row.id

    if sync:
        _deliver_notification_record(
            notif_id=notif_id,
            to_email=clean_email,
            subject=subject,
            body=body,
            session_factory=factory,
            settings=cfg,
        )
        with factory() as db, system_rls_context(db):
            final = db.get(EmailNotification, notif_id)
            return {
                "id": notif_id,
                "delivery_status": final.delivery_status if final else "FAILED",
                "attempt_count": final.attempt_count if final else 0,
                "last_error": final.last_error if final else None,
                "duplicate": False,
            }

    worker = threading.Thread(
        target=_deliver_notification_record,
        kwargs={
            "notif_id": notif_id,
            "to_email": clean_email,
            "subject": subject,
            "body": body,
            "session_factory": factory,
            "settings": cfg,
        },
        daemon=True,
    )
    worker.start()
    return {"id": notif_id, "delivery_status": "PENDING", "duplicate": False}


def notify_user_registered(
    user_id: str,
    email: str,
    full_name: str,
    *,
    language: str = "en",
    settings: Settings | None = None,
    sync: bool = False,
) -> dict[str, Any]:
    """Send welcome email strictly after user registration has committed."""
    return enqueue_email(
        recipient_email=email,
        recipient_user_id=user_id,
        recipient_role="citizen",
        event_type="USER_REGISTERED",
        idempotency_key=f"USER_REGISTERED:{user_id}",
        language=language,
        name=full_name,
        settings=settings,
        sync=sync,
    )


def notify_grievance_event(
    *,
    grievance_id: str,
    citizen_event: str | None = None,
    officer_event: str | None = None,
    admin_event: str | None = None,
    event_version: str = "",
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
    sync: bool = False,
) -> list[dict[str, Any]]:
    """Lookup authorized recipients post-commit and dispatch relevant role emails safely."""
    cfg = settings or get_settings()
    factory = session_factory or get_session_factory(cfg)
    results: list[dict[str, Any]] = []

    with factory() as db, system_rls_context(db):
        grv = db.get(Grievance, grievance_id)
        if grv is None:
            return results
        is_sensitive = bool(grv.sensitive or grv.identity_hiding)
        dept_label = grv.department_assigned or grv.department_id or "Assigned Department"
        status_label = grv.status or "UPDATED"
        lang = grv.language or "en"

        safe_details: dict[str, str] | None = None
        if not is_sensitive:
            cat_parts = [p for p in (grv.category_id, grv.subcategory) if p]
            loc_parts = [p for p in (grv.locality, grv.taluka) if p]
            sla_txt = ""
            if grv.due_date is not None:
                due_str = grv.due_date.strftime("%Y-%m-%d")
                sla_txt = f"{due_str} ({grv.sla_days} days)" if grv.sla_days else due_str
            elif grv.sla_days:
                sla_txt = f"{grv.sla_days} days"
            if grv.sla_risk:
                sla_txt = f"{sla_txt} · {grv.sla_risk}".strip(" ·")
            sub_str = (
                grv.submission_date.strftime("%Y-%m-%d %H:%M UTC")
                if grv.submission_date is not None
                else ""
            )
            safe_details = {
                "category": " — ".join(cat_parts),
                "priority": grv.priority or "",
                "sla_due": sla_txt,
                "location": ", ".join(loc_parts),
                "policy_decision": grv.policy_decision or "",
                "submitted_on": sub_str,
            }

        citizen = db.get(UserAccount, grv.citizen_id)
        officer_roles = ["officer", "admin"] if is_sensitive else ["officer", "officer_basic"]
        officers_stmt = select(UserAccount).where(
            UserAccount.is_active.is_(True),
            UserAccount.role.in_(officer_roles),
        )
        officers = [
            u
            for u in db.scalars(officers_stmt).all()
            if not grv.department_id
            or u.department_id in {None, grv.department_id}
            or u.role == "admin"
        ]
        admins = db.scalars(
            select(UserAccount).where(UserAccount.is_active.is_(True), UserAccount.role == "admin")
        ).all()

        citizen_info = (
            (citizen.user_id, citizen.email, citizen.full_name)
            if citizen and citizen.is_active
            else None
        )
        officer_infos = [(u.user_id, u.email, u.full_name, u.role) for u in officers]
        admin_infos = [(u.user_id, u.email, u.full_name) for u in admins]

    suffix = f":{event_version}" if event_version else ""

    if citizen_event and citizen_info:
        uid, email, name = citizen_info
        results.append(enqueue_email(
            recipient_email=email,
            recipient_user_id=uid,
            recipient_role="citizen",
            event_type=citizen_event,
            idempotency_key=f"{citizen_event}:{grievance_id}:{uid}{suffix}",
            grievance_id=grievance_id,
            language=lang,
            is_sensitive=is_sensitive,
            name=name,
            department=dept_label,
            status=status_label,
            details=safe_details,
            session_factory=factory,
            settings=cfg,
            sync=sync,
        ))

    if officer_event:
        eff_ev = "SENSITIVE_REVIEW_ALERT" if is_sensitive else officer_event
        for uid, email, name, role in officer_infos:
            if is_sensitive and role == "officer_basic":
                continue
            results.append(enqueue_email(
                recipient_email=email,
                recipient_user_id=uid,
                recipient_role=role,
                event_type=eff_ev,
                idempotency_key=f"{eff_ev}:{grievance_id}:{uid}{suffix}",
                grievance_id=grievance_id,
                language="en",
                is_sensitive=is_sensitive,
                name=name,
                department=dept_label,
                status=status_label,
                details=safe_details,
                session_factory=factory,
                settings=cfg,
                sync=sync,
            ))

    if admin_event:
        eff_admin = "ADMIN_SENSITIVE_ALERT" if is_sensitive else admin_event
        for uid, email, name in admin_infos:
            results.append(enqueue_email(
                recipient_email=email,
                recipient_user_id=uid,
                recipient_role="admin",
                event_type=eff_admin,
                idempotency_key=f"{eff_admin}:{grievance_id}:{uid}{suffix}",
                grievance_id=grievance_id,
                language="en",
                is_sensitive=is_sensitive,
                name=name,
                department=dept_label,
                status=status_label,
                details=safe_details,
                session_factory=factory,
                settings=cfg,
                sync=sync,
            ))

    # Optional post-commit WhatsApp alert hook (non-blocking, disabled unless configured).
    if citizen_event or officer_event or admin_event:
        try:
            from backend.app.services.whatsapp import dispatch_whatsapp_grievance_event_async

            dispatch_whatsapp_grievance_event_async(
                event_type=citizen_event or officer_event or admin_event or "STATUS_CHANGED",
                grievance_id=grievance_id,
                language=lang,
                is_sensitive=is_sensitive,
                department=dept_label,
                status=status_label,
                details=safe_details,
                settings=cfg,
            )
        except Exception as exc:
            logger.debug("WhatsApp outbound hook skipped: %s", exc)

    return results


def retry_notification_by_id(
    notif_id: str,
    *,
    session_factory: sessionmaker[Session] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Retry a FAILED email notification synchronously for admin verification."""
    cfg = settings or get_settings()
    factory = session_factory or get_session_factory(cfg)
    with factory() as db, system_rls_context(db):
        row = db.get(EmailNotification, notif_id)
        if row is None:
            raise LookupError(f"Notification '{notif_id}' not found.")
        subject, body = render_email_template(
            row.event_type,
            language=row.language,
            is_sensitive=row.is_sensitive,
            grievance_id=row.grievance_id,
        )
        to_email = row.recipient_email
    _deliver_notification_record(
        notif_id=notif_id,
        to_email=to_email,
        subject=subject,
        body=body,
        session_factory=factory,
        settings=cfg,
    )
    with factory() as db, system_rls_context(db):
        updated = db.get(EmailNotification, notif_id)
        return {
            "id": notif_id,
            "delivery_status": updated.delivery_status if updated else "FAILED",
            "attempt_count": updated.attempt_count if updated else 0,
            "last_error": updated.last_error if updated else None,
        }
