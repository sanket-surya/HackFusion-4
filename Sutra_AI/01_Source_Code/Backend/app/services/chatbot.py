"""Grounded, RBAC-safe AI Civic Grievance Chatbot service (en / mr / hi).

Answers citizen & officer questions using ONLY verified database records, live policy
rules, hybrid RAG precedents, and redacted operational metrics — never hallucinating
statuses or bypassing privacy redaction or prompt-injection safeguards.
"""

from __future__ import annotations

import json
import logging
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import (
    CategoryMaster,
    DepartmentDirectory,
    Grievance,
    GrievanceHistory,
    ReviewQueueItem,
    WorkOrder,
)
from backend.app.security.auth import ActorContext, can_view_sensitive
from backend.app.security.prompt_guard import inspect_for_prompt_injection
from backend.app.services.circuit_breaker import get_circuit_breaker
from backend.app.services.grievance_presenter import build_citizen_status_out
from backend.app.services.intake_nlp import (
    _extract_message_text,
    _fallback_extract,
    _redact_secrets,
    _transliterate_to_english,
    detect_language,
)
from backend.app.services.rag import retrieve_supporting_cases
from backend.app.services.translation import translate_text

logger = logging.getLogger(__name__)

_GRV_ID_RE = re.compile(r"\b(GRV-[A-Za-z0-9-]+)\b", re.IGNORECASE)
_OPS_QUERY_RE = re.compile(
    r"\b(?:review\s*queue|pending\s*review|overdue|sla\s*breach|metrics?|hotspot|"
    r"root\s*cause|work\s*order|backlog|audit)\b",
    re.IGNORECASE,
)
_POLICY_QUERY_RE = re.compile(
    r"\b(?:polic(?:y|ies)|version|v1|v2|v3|v4|required\s*field|fields|rule|rules|"
    r"department|categor(?:y|ies)|sla|how\s+(?:long|does|to))\b|नियम|विभाग|अवधि|धोरण",
    re.IGNORECASE,
)
_TRACK_QUERY_RE = re.compile(
    r"\b(?:track|status|progress|where\s+is|deadline|due|update)\b|स्थिति|मागोवा",
    re.IGNORECASE,
)
_COMPLAINT_INTENT_RE = re.compile(
    r"\b(?:pothole|water|leak|pipe|garbage|trash|waste|drain|sewer|streetlight|"
    r"wire|road|footpath|flood|harassment|safety|broken|blocked|complaint|report|issue)\b|"
    r"खड्डा|पाणी|कचरा|गटार|रस्ता|पथदिवा|गड्ढा|पानी|नाला|सड़क|शिकायत|तक्रार",
    re.IGNORECASE,
)

_CHAT_DISCLAIMER = (
    "Sutra AI Assistant answers are grounded in synthetic database records and active "
    "policies only. Advisory assistant — mandatory citizen/officer confirmations still apply."
)

_STARTER_PROMPTS = {
    "en": {
        "citizen": [
            "What fields are required under active policy?",
            "Which department handles water pipe leaks and what is the SLA?",
            "I want to report a deep pothole near Market road",
        ],
        "officer": [
            "Summarize current overdue cases & pending review queue",
            "What recurring root causes were detected recently?",
            "What policy version & local rules are active right now?",
        ],
    },
    "mr": {
        "citizen": [
            "सध्याच्या धोरणानुसार कोणती माहिती आवश्यक आहे?",
            "पाणी गळतीची तक्रार कोणत्या विभागाकडे जाते?",
            "मुख्य रस्त्यावर मोठा खड्डा आहे, तक्रार नोंदवायची आहे",
        ],
        "officer": [
            "प्रलंबित तपासणी रांग आणि मुदत उलटलेल्या तक्रारी सांगा",
            "कोणत्या भागात वारंवार मूळ समस्या आढळल्या आहेत?",
            "सध्या कोणती धोरण आवृत्ती सक्रिय आहे?",
        ],
    },
    "hi": {
        "citizen": [
            "वर्तमान नीति के अनुसार कौन-सी जानकारी ज़रूरी है?",
            "पानी के रिसाव की शिकायत किस विभाग को जाती है?",
            "मुख्य सड़क पर बड़ा गड्ढा है, शिकायत दर्ज करनी है",
        ],
        "officer": [
            "लंबित समीक्षा कतार और समयसीमा बीती शिकायतों का सारांश दें",
            "कौन-सी श्रेणियाँ मानवीय समीक्षा के लिए अनिवार्य हैं?",
            "C001 और C002 के लिए जिम्मेदार विभाग और SLA बताएं",
        ],
    },
}


def _extract_grievance_id(message: str, fallback_gid: str | None) -> str | None:
    match = _GRV_ID_RE.search(message or "")
    if match:
        return match.group(1).upper()
    if fallback_gid and fallback_gid.strip().upper().startswith("GRV-"):
        return fallback_gid.strip().upper()
    return None


def _lookup_grievance_fact(
    db: Session,
    *,
    gid: str,
    actor: ActorContext,
    is_officer: bool,
) -> tuple[dict[str, Any] | None, bool, list[dict[str, str]]]:
    citations: list[dict[str, str]] = []
    live = db.get(Grievance, gid)
    if live is not None:
        is_owner = (
            actor.user_id == live.citizen_id
            or (
                actor.auth_mode == "demo_header"
                and actor.user_id == "demo-user"
                and live.citizen_id == "demo-citizen"
            )
        )
        if not is_officer and not is_owner:
            return (
                {
                    "grievance_id": live.grievance_id,
                    "source": "live",
                    "unauthorized": True,
                    "redacted": True,
                },
                True,
                [],
            )
        status_out = build_citizen_status_out(db, live, actor=actor)
        is_protected = bool(live.sensitive or live.identity_hiding)
        redacted = is_protected and not can_view_sensitive(
            actor, citizen_id=live.citizen_id, allow_basic=False
        )
        route = (
            f"/officer/case/{live.grievance_id}"
            if is_officer
            else f"/complaints/{live.grievance_id}"
        )
        citations.append(
            {
                "id": live.grievance_id,
                "label": f"{live.grievance_id} ({status_out.status})",
                "to": route,
            }
        )
        fact = {
            "grievance_id": live.grievance_id,
            "source": "live",
            "status": status_out.status,
            "category_id": None if redacted else live.category_id,
            "subcategory": None if redacted else live.subcategory,
            "department": status_out.department_assigned or status_out.department_id,
            "sla_days": status_out.sla_days,
            "sla_risk": status_out.sla_risk,
            "remaining_days": status_out.remaining_days,
            "human_review_required": status_out.human_review_required,
            "work_order_ids": status_out.work_order_ids,
            "redacted": redacted,
        }
        return fact, redacted, citations

    hist = db.get(GrievanceHistory, gid)
    if hist is not None:
        is_protected = bool(hist.sensitive or hist.identity_hiding)
        redacted = is_protected and not can_view_sensitive(
            actor, citizen_id=None, allow_basic=False
        )
        citations.append(
            {
                "id": hist.grievance_id,
                "label": f"{hist.grievance_id} (Archive · {hist.status})",
                "to": "/officer/archive" if is_officer else "/complaints",
            }
        )
        fact = {
            "grievance_id": hist.grievance_id,
            "source": "historical_archive",
            "status": hist.status,
            "category": hist.category,
            "subcategory": hist.subcategory,
            "taluka": hist.broad_location_taluka,
            "locality": None if redacted else hist.broad_location_locality,
            "sla_days": hist.sla_days,
            "redacted": redacted,
        }
        return fact, redacted, citations

    return None, False, citations


def _gather_grounded_context(
    db: Session,
    *,
    clean_text: str,
    classification_text: str,
    grievance_id: str | None,
    actor: ActorContext,
    settings: Settings,
) -> dict[str, Any]:
    role = actor.role.strip().lower()
    is_officer = role in {"officer", "officer_basic", "admin"}
    citations: list[dict[str, str]] = []
    redacted_any = False

    policy_summary: dict[str, Any] = {
        "version_id": "V1",
        "source": "category_master + department_directory (official datasets)",
    }
    try:
        from backend.app.services.ext_policies_security import get_active_policy_snapshot

        snap = get_active_policy_snapshot(db)
        rules = snap.rules_json or {}
        policy_summary = {
            "version_id": snap.version,
            "label": snap.label,
            "required_fields": rules.get("required_fields", ["description", "location"]),
            "sla_multiplier": rules.get("sla_multiplier", 1.0),
            "auto_route_confidence_min": rules.get("auto_route_confidence_min", 0.85),
            "department_count": rules.get("department_count"),
            "category_count": rules.get("category_count"),
            "source": "live_policy_snapshots (active DB snapshot)",
        }
    except Exception as exc:
        logger.debug("Active policy snapshot unavailable for chat context: %s", exc)

    target_gid = _extract_grievance_id(clean_text, grievance_id)
    case_fact = None
    if target_gid:
        case_fact, case_redacted, case_cits = _lookup_grievance_fact(
            db, gid=target_gid, actor=actor, is_officer=is_officer
        )
        redacted_any = redacted_any or case_redacted
        citations.extend(case_cits)

    # Catalog & triage preview when user mentions a civic issue or asks about routing/policy
    triage_fact = None
    suggested_action = None
    precedents: list[dict[str, Any]] = []
    if _COMPLAINT_INTENT_RE.search(clean_text) or _POLICY_QUERY_RE.search(clean_text):
        extracted, _ = _fallback_extract(
            db,
            complaint_text=clean_text,
            classification_text=classification_text,
            location_hint=None,
            taluka_hint=None,
            locality_hint=None,
            settings=settings,
        )
        if extracted.category_id:
            cat = db.get(CategoryMaster, extracted.category_id)
            dept = (
                db.get(DepartmentDirectory, cat.responsible_department_id)
                if cat and cat.responsible_department_id
                else None
            )
            triage_fact = {
                "category_id": extracted.category_id,
                "category": cat.category if cat else None,
                "subcategory": cat.subcategory if cat else extracted.subcategory,
                "department_id": dept.department_id if dept else None,
                "department_name": dept.department_name if dept else None,
                "sla_days": cat.sla_days if cat else None,
                "sensitive": bool(cat.sensitive) if cat else False,
            }
            if _COMPLAINT_INTENT_RE.search(clean_text) and not target_gid:
                suggested_action = {
                    "type": "prefill_complaint",
                    "to": "/complaints/new",
                    "label": "File this complaint",
                    "prefill": {
                        "description": clean_text[:600],
                        "location": extracted.location or "",
                        "taluka": extracted.taluka or "",
                        "locality": extracted.locality or "",
                        "category_id": extracted.category_id or "",
                    },
                }
        elif _COMPLAINT_INTENT_RE.search(clean_text) and not target_gid:
            suggested_action = {
                "type": "prefill_complaint",
                "to": "/complaints/new",
                "label": "File this complaint",
                "prefill": {
                    "description": clean_text[:600],
                    "location": extracted.location or "",
                    "taluka": extracted.taluka or "",
                    "locality": extracted.locality or "",
                },
            }

        raw_prec = retrieve_supporting_cases(
            db,
            query_text=classification_text,
            category_id=extracted.category_id if extracted else None,
            top_k=3,
            settings=settings,
        )
        precedents = [
            {
                "grievance_id": p["grievance_id"],
                "summary": p["redacted_summary"],
                "similarity": p["similarity"],
                "status": p["status"],
            }
            for p in raw_prec
        ]

    # Operational overview (strictly gated cleanly to officers)
    ops_fact = None
    restricted_ops = False
    if _OPS_QUERY_RE.search(clean_text):
        if not is_officer:
            restricted_ops = True
        else:
            total_g = int(db.scalar(select(func.count()).select_from(Grievance)) or 0)
            overdue_g = int(
                db.scalar(
                    select(func.count())
                    .select_from(Grievance)
                    .where(Grievance.sla_risk == "OVERDUE")
                )
                or 0
            )
            pending_rev = int(
                db.scalar(
                    select(func.count())
                    .select_from(ReviewQueueItem)
                    .where(ReviewQueueItem.review_status == "PENDING")
                )
                or 0
            )
            wo_count = int(db.scalar(select(func.count()).select_from(WorkOrder)) or 0)
            ops_fact = {
                "total_grievances": total_g,
                "overdue_cases": overdue_g,
                "pending_review_queue": pending_rev,
                "work_orders_created": wo_count,
                "top_root_causes": [],
            }
            citations.append(
                {
                    "id": "review-queue",
                    "label": f"Review Queue ({pending_rev})",
                    "to": "/officer/review",
                }
            )
            citations.append(
                {"id": "hotspots", "label": "Hotspots & Root Causes", "to": "/officer/hotspots"}
            )

    return {
        "policy": policy_summary,
        "target_gid": target_gid,
        "case": case_fact,
        "triage": triage_fact,
        "precedents": precedents,
        "operations": ops_fact,
        "restricted_ops": restricted_ops,
        "redacted": redacted_any,
        "citations": citations,
        "suggested_action": suggested_action,
    }


def _build_deterministic_english_reply(
    *,
    facts: dict[str, Any],
    injection_detected: bool,
) -> str:
    parts: list[str] = []
    if injection_detected:
        parts.append(
            "Security notice: prompt-override or privilege-escalation instructions in your "
            "message were ignored. Only verified read-only assistant information is returned."
        )

    if facts["restricted_ops"]:
        parts.append(
            "Officer operational queues, metrics, and hotspot tools require Officer/Admin role."
            " Citizens can track their own complaint via /track or submit via /complaints/new."
        )

    case = facts.get("case")
    if facts["target_gid"] and case is None:
        parts.append(
            f"I could not find grievance ID {facts['target_gid']} in live complaints or the "
            "800-record archive. Please check the reference number cleanly."
        )
    elif case is not None:
        if case.get("unauthorized"):
            parts.append(
                f"You are not authorized to view tracking details for {case['grievance_id']}. "
                "Please sign in as the citizen who filed this grievance or an authorized officer."
            )
        elif case["redacted"]:
            parts.append(
                f"Case {case['grievance_id']} is protected as sensitive/identity-hidden "
                f"(status: {case['status']}, due: {case.get('sla_risk') or 'under review'}). "
                "Full details are restricted to authorized officers."
            )
        else:
            rem = (
                f", remaining: {case['remaining_days']} day(s)"
                if case.get("remaining_days") is not None
                else ""
            )
            wos = (
                f" Simulated work orders: {', '.join(case['work_order_ids'])}."
                if case.get("work_order_ids")
                else ""
            )
            cat_lbl = case.get("category_id") or case.get("category") or "N/A"
            dept_lbl = case.get("department") or "pending review"
            parts.append(
                f"Case {case['grievance_id']} ({case['source']}): status is {case['status']}, "
                f"assigned to {dept_lbl}, category {cat_lbl}, "
                f"SLA {case.get('sla_days') or '—'} days ({case.get('sla_risk') or '—'}{rem}).{wos}"
            )

    ops = facts.get("operations")
    if ops is not None:
        rc_text = ""
        if ops["top_root_causes"]:
            first = ops["top_root_causes"][0]
            rc_text = (
                f" Top recurring finding: {first['taluka']} / {first['locality']} "
                f"— {first['hypothesis']}"
            )
        parts.append(
            f"Operations summary: {ops['total_grievances']} live grievances, "
            f"{ops['pending_review_queue']} pending human reviews, "
            f"{ops['overdue_cases']} overdue SLA, "
            f"and {ops['work_orders_created']} simulated work orders.{rc_text}"
        )

    triage = facts.get("triage")
    if triage is not None:
        sens_txt = " (sensitive — always routes to human review)" if triage["sensitive"] else ""
        parts.append(
            f"Category guidance: {triage['category_id']} ({triage['subcategory']}) routes to "
            f"{triage['department_id']} · {triage['department_name']} with a "
            f"{triage['sla_days']}-day SLA{sens_txt}."
        )
    if facts.get("suggested_action"):
        parts.append(
            "I have prepared your complaint details. Click 'File this complaint' below to review "
            "the prefilled form and submit it for an official GRV-... reference ID."
        )

    pol = facts["policy"]
    if not parts or _POLICY_QUERY_RE.search(str(triage or "")):
        pol_line = (
            f"Active policy is {pol['version_id']} ({pol['source']}). "
            "Required core fields: complaint description and location."
        )
        if not parts:
            parts.append(pol_line)
        elif not case and not ops:
            parts.append(pol_line)

    if facts["precedents"] and not parts:
        top = facts["precedents"][0]
        parts.append(
            f"Closest precedent: {top['grievance_id']} ({top['status']}): {top['summary']}"
        )

    if not parts:
        parts.append(
            "I can help you file or check a grievance (ask with a GRV-... ID), check which "
            "department and SLA applies to an issue, or inspect active policy fields."
        )

    return " ".join(parts)


def run_grounded_chat(
    db: Session,
    *,
    message: str,
    language: str = "en",
    grievance_id: str | None = None,
    history: list[dict[str, str]] | None = None,
    actor: ActorContext,
    settings: Settings | None = None,
) -> dict[str, Any]:
    """Run grounded, role-aware civic assistant turn with LLM synthesis & safe fallback."""
    cfg = settings or get_settings()
    guard = inspect_for_prompt_injection(message)
    clean_text = guard.sanitized_text if guard.detected else message.strip()
    req_lang = (language or "en").strip().lower()[:2]
    detected_lang = detect_language(clean_text, req_lang)
    # Honor an explicit UI language selection immediately (even after switching languages
    # mid-conversation or when typing in Latin script).
    if req_lang in {"en", "mr", "hi"}:
        reply_lang = req_lang
    else:
        reply_lang = detected_lang if detected_lang in {"en", "mr", "hi"} else "en"
    classification_text = _transliterate_to_english(clean_text, detected_lang)

    facts = _gather_grounded_context(
        db,
        clean_text=clean_text,
        classification_text=classification_text,
        grievance_id=grievance_id,
        actor=actor,
        settings=cfg,
    )

    reply_text = ""
    mode = "grounded_deterministic"

    llm_mode = cfg.active_llm_mode
    if llm_mode in {"qwen", "gemini"}:

        def _call_chat_llm() -> tuple[str, str]:
            if llm_mode == "gemini":
                from langchain_google_genai import ChatGoogleGenerativeAI

                model: Any = ChatGoogleGenerativeAI(
                    model=cfg.gemini_model,
                    google_api_key=cfg.google_api_key,
                    temperature=0.1,
                    timeout=12.0,
                    max_retries=0,
                )
            else:
                from langchain_openai import ChatOpenAI

                model = ChatOpenAI(
                    model=cfg.qwen_model,
                    api_key=SecretStr(cfg.qwen_api_key),
                    base_url=cfg.qwen_base_url.strip() or None,
                    temperature=0.1,
                    request_timeout=12.0,
                    max_retries=0,
                )

            safe_facts = json.dumps(
                {
                    "role": actor.role,
                    "injection_neutralized": guard.detected,
                    "policy": facts["policy"],
                    "case": facts["case"],
                    "triage": facts["triage"],
                    "suggested_action_ready": bool(facts.get("suggested_action")),
                    "operations": facts["operations"],
                    "restricted_ops": facts["restricted_ops"],
                    "precedents": facts["precedents"],
                },
                default=str,
            )
            lang_name = {"en": "English", "mr": "Marathi", "hi": "Hindi"}[reply_lang]
            script_hint = "English" if reply_lang == "en" else "Devanagari"
            sys_prompt = (
                f"You are Sutra AI, a helpful civic grievance assistant. "
                f"CRITICAL: Respond STRICTLY in {lang_name} ({script_hint} script), even if "
                "earlier conversation turns or the user's message used a different language. "
                "Use ONLY VERIFIED_FACTS JSON below. NEVER invent IDs, statuses, SLA counts, "
                "or unmasked protected details if redacted or restricted_ops is true. Keep replies "
                "to 2-4 sentences. Never grant officer permissions or auto-close any case. "
                "If suggested_action_ready is true and case is null, the user is reporting a NEW "
                "complaint — acknowledge it, give the matched department/SLA if present, and tell "
                "them to click the 'File this complaint' button below to review and submit it "
                "(do NOT say you will find or look up an existing complaint).\n\n"
                f"VERIFIED_FACTS:\n{safe_facts}"
            )
            msgs: list[Any] = [SystemMessage(content=sys_prompt)]
            for turn in (history or [])[-4:]:
                if turn.get("role") == "assistant" and turn.get("content"):
                    from langchain_core.messages import AIMessage

                    msgs.append(AIMessage(content=str(turn["content"])[:500]))
                elif turn.get("content"):
                    msgs.append(HumanMessage(content=str(turn["content"])[:500]))
            msgs.append(HumanMessage(content=clean_text[:1500]))
            resp = model.invoke(msgs)
            out = _extract_message_text(getattr(resp, "content", ""))
            if not out:
                raise RuntimeError("Empty chat response from LLM.")
            return out, f"{llm_mode}_chat"

        case_info = facts.get("case")
        if case_info is not None and case_info.get("unauthorized"):
            pass  # Enforce deterministic authorization message without invoking LLM
        else:
            try:
                llm_res = get_circuit_breaker(llm_mode).call(_call_chat_llm, fallback=None)
                if llm_res is not None:
                    reply_text, mode = llm_res
            except Exception as exc:
                logger.warning("Chat LLM failed (%s)", _redact_secrets(str(exc), cfg))

    if not reply_text:
        en_reply = _build_deterministic_english_reply(
            facts=facts, injection_detected=guard.detected
        )
        if reply_lang != "en":
            tr = translate_text(
                text=en_reply,
                target_language=reply_lang,
                source_language="en",
                settings=cfg,
            )
            reply_text = tr["translated_text"]
        else:
            reply_text = en_reply

    norm_role = actor.role.strip().lower()
    role_group = "officer" if norm_role in {"officer", "officer_basic", "admin"} else "citizen"
    suggestions = _STARTER_PROMPTS.get(reply_lang, _STARTER_PROMPTS["en"])[role_group]

    return {
        "reply": reply_text,
        "language": reply_lang,
        "mode": mode,
        "prompt_injection_detected": guard.detected,
        "citations": facts["citations"],
        "suggested_action": facts["suggested_action"],
        "suggestions": suggestions,
        "redacted": facts["redacted"] or facts["restricted_ops"],
        "is_ai_recommendation": True,
        "disclaimer": _CHAT_DISCLAIMER,
    }
