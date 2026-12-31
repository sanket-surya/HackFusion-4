"""Twilio WhatsApp notification & inbound complaint intake service (zero new dependencies).

Uses httpx against Twilio's REST API so no extra SDK package is required.
Supports:
- Outbound multilingual alerts (en / hi / mr) hooked post-commit from notify_grievance_event().
- Strict sensitive-case redaction (never sends complaint body/location/category on WhatsApp).
- Inbound TwiML webhook handling: HELP, TRACK GRV-..., and new complaint filing through
  the real Sutra AI LangGraph + ComplementNB + department routing pipeline.
"""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import logging
import re
import threading
from typing import Any
from xml.sax.saxutils import escape as xml_escape

import httpx
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import Grievance
from backend.app.graph.workflow import resume_or_submit_grievance, run_intake_draft_workflow
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.schemas.intake import IntakeDraftRequest
from backend.app.security.auth import ActorContext
from backend.app.services.intake_nlp import detect_language

logger = logging.getLogger(__name__)

_PHONE_RE = re.compile(r"^\+?[1-9]\d{7,15}$")
_GRV_ID_RE = re.compile(r"\b(GRV-[A-Za-z0-9-]+)\b", re.IGNORECASE)
_SECRET_RE = re.compile(r"(AC[0-9a-f]{32}|token|secret|auth)\s*[:=]?\s*\S*", re.IGNORECASE)

# Maps grievance_id -> normalized "whatsapp:+<digits>" for inbound WhatsApp submitters.
_MAP_LOCK = threading.Lock()
_GRIEVANCE_PHONES: dict[str, str] = {}


def normalize_whatsapp_number(raw: str) -> str:
    """Normalize '+91 98765 43210' or 'whatsapp:+919876543210' to 'whatsapp:+919876543210'."""
    val = (raw or "").strip()
    if val.lower().startswith("whatsapp:"):
        val = val[9:].strip()
    compact = re.sub(r"[\s()-]+", "", val)
    if not _PHONE_RE.match(compact):
        raise ValueError(f"Invalid WhatsApp phone number: {raw[:24]}")
    if not compact.startswith("+"):
        compact = f"+{compact}"
    return f"whatsapp:{compact}"


def register_grievance_whatsapp(grievance_id: str, phone: str) -> None:
    """Remember sender's WhatsApp number so post-commit status alerts reach them."""
    try:
        clean = normalize_whatsapp_number(phone)
    except ValueError:
        return
    with _MAP_LOCK:
        _GRIEVANCE_PHONES[grievance_id] = clean


def get_recipients_for_grievance(grievance_id: str, settings: Settings) -> list[str]:
    """Return deduplicated WhatsApp recipients for a grievance event."""
    targets: list[str] = []
    with _MAP_LOCK:
        linked = _GRIEVANCE_PHONES.get(grievance_id)
        if linked:
            targets.append(linked)
    raw_defaults = (settings.whatsapp_default_recipient or "").strip()
    if raw_defaults:
        for item in raw_defaults.split(","):
            item = item.strip()
            if not item:
                continue
            try:
                norm = normalize_whatsapp_number(item)
                if norm not in targets:
                    targets.append(norm)
            except ValueError:
                logger.warning("Skipping invalid WHATSAPP_DEFAULT_RECIPIENT entry.")
    return targets


def _redact_wa_error(raw: object) -> str:
    msg = str(raw or "WhatsApp send failed")
    return _SECRET_RE.sub("[REDACTED]", msg)[:300]


def verify_twilio_signature(
    *,
    url: str,
    params: dict[str, str],
    signature: str,
    auth_token: str,
) -> bool:
    """Validate Twilio X-Twilio-Signature (HMAC-SHA1 base64 over URL + sorted form params)."""
    if not signature or not auth_token:
        return False
    payload = url + "".join(f"{k}{params[k]}" for k in sorted(params))
    digest = hmac.new(auth_token.encode("utf-8"), payload.encode("utf-8"), hashlib.sha1).digest()
    expected = base64.b64encode(digest).decode("ascii")
    return hmac.compare_digest(expected, signature.strip())


def format_whatsapp_alert(
    *,
    event_type: str,
    grievance_id: str,
    language: str = "en",
    is_sensitive: bool = False,
    department: str = "Assigned Department",
    status: str = "UPDATED",
    details: dict[str, str] | None = None,
) -> str:
    """Render concise, privacy-safe WhatsApp alert message in en / hi / mr."""
    lang = (language or "en").strip().lower()[:2]
    if is_sensitive:
        if lang == "mr":
            return (
                f"Sutra AI | गोपनीय सूचना\n"
                f"संदर्भ: {grievance_id}\n"
                "संवेदनशील तक्रार मानवी अधिकारी पडताळणीसाठी पाठवली आहे. "
                "गोपनीयतेसाठी तपशील WhatsApp वर दाखवलेले नाहीत."
            )
        if lang == "hi":
            return (
                f"Sutra AI | गोपनीय सूचना\n"
                f"संदर्भ: {grievance_id}\n"
                "संवेदनशील शिकायत मानवीय अधिकारी समीक्षा हेतु भेजी गई है। "
                "गोपनीयता हेतु विवरण WhatsApp पर नहीं भेजे गए हैं।"
            )
        return (
            f"Sutra AI | Confidential Alert\n"
            f"Ref: {grievance_id}\n"
            "A protected grievance requires authorized human review. "
            "Details are withheld from WhatsApp for privacy."
        )

    ev = event_type.strip().upper().replace("_", " ").title()
    header = {
        "mr": (
            f"*Sutra AI अपडेट* ({ev})\nसंदर्भ: *{grievance_id}*\n"
            f"विभाग: {department}\nस्थिती: {status}"
        ),
        "hi": (
            f"*Sutra AI अपडेट* ({ev})\nसंदर्भ: *{grievance_id}*\n"
            f"विभाग: {department}\nस्थिति: {status}"
        ),
    }.get(
        lang,
        f"*Sutra AI Update* ({ev})\nRef: *{grievance_id}*\nDept: {department}\nStatus: {status}",
    )
    if not details:
        return header

    extras: list[str] = []
    if details.get("category"):
        extras.append(f"Category: {details['category']}")
    if details.get("priority"):
        extras.append(f"Priority: {details['priority']}")
    if details.get("sla_due"):
        extras.append(f"SLA: {details['sla_due']}")
    if details.get("location"):
        extras.append(f"Area: {details['location']}")
    if details.get("policy_decision"):
        extras.append(f"Decision: {details['policy_decision']}")
    return header + ("\n" + "\n".join(extras) if extras else "")


def send_whatsapp_message(
    *,
    to_number: str,
    body: str,
    content_variables: dict[str, str] | None = None,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Send a single WhatsApp message via Twilio REST API (Body or ContentSid) or console."""
    cfg = settings or get_settings()
    mode = cfg.active_whatsapp_mode
    if mode == "disabled":
        return {"status": "SKIPPED", "provider": "disabled", "error": "WhatsApp disabled"}

    try:
        to_norm = normalize_whatsapp_number(to_number)
    except ValueError as exc:
        return {"status": "FAILED", "provider": mode, "error": str(exc)}

    clean_body = (body or "").strip()[:1500]
    if not clean_body:
        return {"status": "FAILED", "provider": mode, "error": "Empty message body"}

    if mode == "console":
        logger.info("[WhatsApp console] to=%s body=%s", to_norm, clean_body[:200])
        return {"status": "SENT", "provider": "console", "to": to_norm}

    from_norm = normalize_whatsapp_number(cfg.twilio_whatsapp_from)
    url = f"https://api.twilio.com/2010-04-01/Accounts/{cfg.twilio_account_sid.strip()}/Messages.json"
    form_data: dict[str, str] = {"From": from_norm, "To": to_norm}
    content_sid = (cfg.twilio_content_sid or "").strip()
    if content_sid:
        vars_map = content_variables or {"1": clean_body[:200], "2": "Sutra AI"}
        form_data["ContentSid"] = content_sid
        form_data["ContentVariables"] = json.dumps(vars_map, ensure_ascii=False)
    else:
        form_data["Body"] = clean_body
    try:
        resp = httpx.post(
            url,
            data=form_data,
            auth=(cfg.twilio_account_sid.strip(), cfg.twilio_auth_token.strip()),
            timeout=10.0,
        )
        if 200 <= resp.status_code < 300:
            sid = ""
            try:
                sid = str(resp.json().get("sid") or "")
            except Exception:
                sid = ""
            return {"status": "SENT", "provider": "twilio", "sid": sid, "to": to_norm}
        return {
            "status": "FAILED",
            "provider": "twilio",
            "error": _redact_wa_error(f"HTTP {resp.status_code}: {resp.text[:200]}"),
        }
    except Exception as exc:
        return {"status": "FAILED", "provider": "twilio", "error": _redact_wa_error(exc)}


def dispatch_whatsapp_grievance_event_async(
    *,
    event_type: str,
    grievance_id: str,
    language: str = "en",
    is_sensitive: bool = False,
    department: str = "Assigned Department",
    status: str = "UPDATED",
    details: dict[str, str] | None = None,
    settings: Settings | None = None,
) -> None:
    """Fire non-blocking outbound WhatsApp alerts post-commit if configured."""
    cfg = settings or get_settings()
    if cfg.active_whatsapp_mode == "disabled":
        return
    recipients = get_recipients_for_grievance(grievance_id, cfg)
    if not recipients:
        return
    body = format_whatsapp_alert(
        event_type=event_type,
        grievance_id=grievance_id,
        language=language,
        is_sensitive=is_sensitive,
        department=department,
        status=status,
        details=details,
    )

    def _run() -> None:
        sla_part = f" · {details['sla_due']}" if details and details.get("sla_due") else ""
        vars_map = {
            "1": f"{grievance_id} ({status})",
            "2": f"{department}{sla_part}",
        }
        for recipient in recipients:
            res = send_whatsapp_message(
                to_number=recipient,
                body=body,
                content_variables=vars_map,
                settings=cfg,
            )
            if res.get("status") != "SENT":
                logger.warning("WhatsApp alert failed for %s: %s", grievance_id, res.get("error"))

    threading.Thread(target=_run, daemon=True).start()


def build_twiml_reply(message: str) -> str:
    """Wrap reply text safely into Twilio TwiML XML."""
    safe = xml_escape((message or "").strip()[:1500])
    return f'<?xml version="1.0" encoding="UTF-8"?><Response><Message>{safe}</Message></Response>'


def _handle_track_command(db: Session, gid: str, lang: str) -> str:
    row = db.get(Grievance, gid.upper())
    if row is None:
        return {
            "mr": f"तक्रार क्रमांक {gid.upper()} सापडला नाही. कृपया योग्य GRV-... आयडी पाठवा.",
            "hi": f"शिकायत संख्या {gid.upper()} नहीं मिली। कृपया सही GRV-... आईडी भेजें।",
        }.get(lang, f"Grievance {gid.upper()} was not found. Please check your GRV-... ID.")

    if row.sensitive or row.identity_hiding:
        return (
            f"Sutra AI | {row.grievance_id}\n"
            f"Status: {row.status}\n"
            "This is a protected grievance. Detailed info is restricted to the Sutra AI portal."
        )
    due = row.due_date.strftime("%Y-%m-%d") if row.due_date is not None else "Pending"
    dept = row.department_assigned or row.department_id or "Pending review"
    return (
        f"*Sutra AI | {row.grievance_id}*\n"
        f"Status: {row.status}\n"
        f"Dept: {dept}\n"
        f"Priority: {row.priority}\n"
        f"SLA Due: {due} ({row.sla_risk or 'ON_TRACK'})"
    )


def handle_inbound_whatsapp(
    db: Session,
    *,
    from_number: str,
    body_text: str,
    settings: Settings | None = None,
) -> str:
    """Process inbound WhatsApp message: HELP, TRACK GRV-..., or file a real grievance."""
    cfg = settings or get_settings()
    clean = (body_text or "").strip()
    if not clean:
        return "Please send your complaint text (English/Hindi/Marathi), or send HELP."

    lang = detect_language(clean, "en")
    low = clean.lower()

    if low in {"help", "hi", "hello", "start", "menu", "मदद", "मदत", "नमस्ते", "नमस्कार"}:
        if lang == "mr":
            return (
                "नमस्कार! *Sutra AI WhatsApp* मध्ये आपले स्वागत आहे.\n"
                "• तक्रार नोंदवण्यासाठी थेट तुमची समस्या आणि परिसर लिहून पाठवा.\n"
                "• स्थिती पाहण्यासाठी: *TRACK GRV-LIVE-XXXXXX*"
            )
        if lang == "hi":
            return (
                "नमस्ते! *Sutra AI WhatsApp* में आपका स्वागत है।\n"
                "• शिकायत दर्ज करने के लिए सीधे समस्या और क्षेत्र लिखकर भेजें।\n"
                "• स्थिति देखने के लिए: *TRACK GRV-LIVE-XXXXXX*"
            )
        return (
            "Welcome to *Sutra AI WhatsApp*!\n"
            "• To file a complaint: send your issue and area in English, Hindi, or Marathi.\n"
            "• To track status: send *TRACK GRV-LIVE-XXXXXX*"
        )

    match = _GRV_ID_RE.search(clean)
    if match and (low.startswith("track") or low.startswith("status") or len(clean.split()) <= 3):
        return _handle_track_command(db, match.group(1), lang)

    if len(clean) < 10:
        return (
            "Please describe your issue in a full sentence (including area/landmark), "
            "or send *TRACK GRV-LIVE-XXXXXX* to check status."
        )

    # Create a stable citizen ID derived safely from hashed sender phone (no raw phone stored).
    sender_norm = from_number
    try:
        sender_norm = normalize_whatsapp_number(from_number)
    except ValueError:
        sender_norm = (from_number or "unknown").strip()
    phone_hash = hashlib.sha256(sender_norm.encode("utf-8")).hexdigest()[:12].upper()
    wa_citizen_id = f"WA-{phone_hash}"

    actor = ActorContext(
        user_id=wa_citizen_id,
        role="citizen",
        auth_mode="whatsapp_webhook",
        department_id=None,
    )

    draft = run_intake_draft_workflow(
        db,
        IntakeDraftRequest(
            citizen_id=wa_citizen_id,
            complaint_text=clean[:2000],
            language=lang,
        ),
        settings=cfg,
    )
    submit_payload = GrievanceSubmitRequest(
        thread_id=draft.thread_id,
        original_text=clean[:2000],
        language=lang,
        description=draft.description or clean[:1000],
        category_id=draft.category_id,
        subcategory=draft.subcategory,
        location=draft.location,
        taluka=draft.taluka,
        locality=draft.locality,
        urgency=draft.urgency or "MEDIUM",
        citizen_confirmed=True,
    )
    final_state = resume_or_submit_grievance(db, submit_payload, settings=cfg, actor=actor)
    gid = str(final_state["grievance_id"])
    register_grievance_whatsapp(gid, sender_norm)

    row = db.get(Grievance, gid)
    is_sens = bool(row and (row.sensitive or row.identity_hiding))
    if is_sens:
        return (
            f"*Sutra AI — Complaint Recorded*\n"
            f"Ref: *{gid}*\n"
            "Your complaint has been flagged as confidential and routed for authorized "
            "human officer review. Details are omitted from WhatsApp for your privacy."
        )

    dept = (
        (row.department_assigned or row.department_id)
        if row
        else (draft.department_name or "Assigned Dept")
    )
    sla = f"{row.sla_days} days" if row and row.sla_days else "Standard SLA"
    status_val = row.status if row else "OPEN"
    return (
        f"*Sutra AI — Complaint Filed*\n"
        f"Ref: *{gid}*\n"
        f"Dept: {dept}\n"
        f"SLA: {sla}\n"
        f"Status: {status_val}\n\n"
        f"Reply *TRACK {gid}* anytime for live status updates."
    )
