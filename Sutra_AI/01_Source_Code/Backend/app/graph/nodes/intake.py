"""Stage 1 LangGraph nodes: intake extraction, structured validation, and citizen confirmation."""

from __future__ import annotations

from typing import Any

from langchain_core.runnables import RunnableConfig
from langgraph.types import interrupt
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import CategoryMaster, DepartmentDirectory
from backend.app.graph.state import GrievanceState
from backend.app.ml.sensitive_classifier import predict_sensitivity, predict_sensitivity_any
from backend.app.observability.langfuse_client import TraceSession
from backend.app.policy.confidence import evaluate_confidence
from backend.app.services.intake_llm import run_structured_intake
from backend.app.services.intake_nlp import detect_language, extract_location_components
from backend.app.services.voice_stt import transcribe_voice_complaint


def resolve_node_runtime(
    config: RunnableConfig | None = None,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> tuple[Session, Settings]:
    """Resolve DB session and Settings from RunnableConfig with optional fallback defaults."""
    configurable = (config or {}).get("configurable") or {}
    resolved_session = configurable.get("db_session") or session
    if resolved_session is None:
        raise ValueError(
            "Database session must be provided via config['configurable']['db_session'] "
            "or default session."
        )
    resolved_settings = configurable.get("settings") or settings or get_settings()
    return resolved_session, resolved_settings


def _holistic_priority(default_priority: str, *, sentiment: str, affected_scope: str) -> str:
    """Adjust priority holistically using severity, sentiment, and affected population scope."""
    rank = {"LOW": 0, "MEDIUM": 1, "HIGH": 2, "CRITICAL": 3}
    inv = {0: "LOW", 1: "MEDIUM", 2: "HIGH", 3: "CRITICAL"}
    base = rank.get(default_priority, 1)
    is_public_urgent = affected_scope == "PUBLIC_HAZARD" or (
        sentiment == "URGENT" and affected_scope == "LOCALITY"
    )
    if is_public_urgent:
        base = max(base, 2)
    return inv[base]


def voice_transcribe_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 0: Transcribe voice complaint inside LangGraph when audio/transcript is supplied."""
    has_voice = bool(state.get("audio_base64") or state.get("transcript_override"))
    if not has_voice or (state.get("original_text") or "").strip():
        return state

    _, cfg = resolve_node_runtime(config, session=session, settings=settings)
    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step(
        "voice_transcription",
        as_type="tool",
        input_data={
            "audio_filename": state.get("audio_filename") or "voice_note.wav",
            "mime_type": state.get("mime_type") or "audio/wav",
            "requested_language": state.get("language") or "en",
            "has_audio_bytes": bool(state.get("audio_base64")),
            "has_transcript_override": bool(state.get("transcript_override")),
        },
    ) as step:
        transcribed_text, detected_lang, transcription_mode = transcribe_voice_complaint(
            audio_base64=state.get("audio_base64"),
            audio_filename=state.get("audio_filename") or "voice_note.wav",
            mime_type=state.get("mime_type") or "audio/wav",
            transcript_override=state.get("transcript_override"),
            language=state.get("language") or "en",
            settings=cfg,
        )
        ml_flagged = predict_sensitivity(transcribed_text, settings=cfg).is_sensitive
        step.set_result(
            output_data={
                "transcription_mode": transcription_mode,
                "detected_language": detected_lang,
                "transcript_preview": (
                    "[REDACTED SENSITIVE TRANSCRIPT]"
                    if ml_flagged
                    else transcribed_text[:300]
                ),
            },
            attributes={
                "transcription_mode": transcription_mode,
                "language": detected_lang,
                "audio_filename": state.get("audio_filename") or "voice_note.wav",
            },
        )
    return {
        **state,
        "original_text": transcribed_text,
        "language": detected_lang,
        "transcription_mode": transcription_mode,
        "audio_base64": None,
    }


def intake_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 1: Structured intake bounded to DB category_master + Langfuse generation span."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    grievance_id = state["grievance_id"]
    trace = TraceSession.load_or_create(
        grievance_id=grievance_id,
        trace_id=state.get("trace_id"),
        settings=cfg,
    )

    with trace.observe_step("intake_generation", as_type="generation") as step:
        from backend.app.security.prompt_guard import inspect_for_prompt_injection

        guard = inspect_for_prompt_injection(state["original_text"])
        clean_for_intake = guard.sanitized_text if guard.detected else state["original_text"]
        lang = detect_language(clean_for_intake, state.get("language", "en"))
        extracted, meta = run_structured_intake(
            db_session,
            complaint_text=clean_for_intake,
            language=lang,
            location_hint=state.get("location"),
            taluka_hint=state.get("taluka"),
            locality_hint=state.get("locality"),
            settings=cfg,
        )

        cat: CategoryMaster | None = (
            db_session.get(CategoryMaster, extracted.category_id)
            if extracted.category_id
            else None
        )
        dept: DepartmentDirectory | None = (
            db_session.get(DepartmentDirectory, cat.responsible_department_id)
            if cat and cat.responsible_department_id
            else None
        )

        raw_conf = (
            state["confidence_override"]
            if "confidence_override" in state and state["confidence_override"] is not None
            else extracted.confidence
        )
        conf, conf_level = evaluate_confidence(raw_conf)

        token_usage = {
            "prompt_tokens": meta.prompt_tokens,
            "completion_tokens": meta.completion_tokens,
            "total_tokens": meta.total_tokens,
        }
        is_protected = bool(
            (cat and (cat.sensitive or cat.identity_hiding))
            or predict_sensitivity(state["original_text"], settings=cfg).is_sensitive
        )
        safe_complaint = (
            "[REDACTED SENSITIVE COMPLAINT]" if is_protected else state["original_text"][:500]
        )
        safe_loc_hint = (
            "[PROTECTED]"
            if is_protected
            else (
                state.get("location")
                or state.get("locality")
                or state.get("taluka")
                or "None"
            )
        )
        step.set_result(
            input_data=[
                {
                    "role": "system",
                    "content": (
                        "Structured civic grievance extraction bounded to 30 DB categories "
                        "(prompt_version=intake-v1.0). Output JSON category_id, location, "
                        "urgency, sentiment, affected_scope, confidence, concise_rationale."
                    ),
                },
                {
                    "role": "user",
                    "content": (
                        f"Language: {lang} | Location hint: {safe_loc_hint} | "
                        f"Complaint: {safe_complaint}"
                    ),
                },
            ],
            output_data={
                "role": "assistant",
                "content": {
                    "category_id": cat.category_id if cat else None,
                    "subcategory": cat.subcategory if cat else None,
                    "department_id": dept.department_id if dept else None,
                    "location": "[PROTECTED]" if is_protected else extracted.location,
                    "taluka": "[PROTECTED]" if is_protected else extracted.taluka,
                    "locality": "[PROTECTED]" if is_protected else extracted.locality,
                    "urgency": extracted.urgency,
                    "sentiment": extracted.sentiment,
                    "affected_scope": extracted.affected_scope,
                    "confidence": conf,
                    "confidence_level": conf_level,
                    "missing_information": extracted.missing_information,
                    "concise_rationale": extracted.concise_rationale,
                },
            },
            model_name=meta.model_name,
            token_usage=token_usage,
            attributes={
                "prompt_version": "intake-v1.0",
                "llm_mode": meta.llm_mode,
                "confidence": conf,
                "confidence_level": conf_level,
                "category_suggestion": cat.category_id if cat else None,
                "language": lang,
            },
        )

    return {
        **state,
        "language": lang,
        "description": extracted.description,
        "category_id": cat.category_id if cat else None,
        "subcategory": cat.subcategory if cat else None,
        "department_id": dept.department_id if dept else None,
        "taluka": extracted.taluka,
        "locality": extracted.locality,
        "location": extracted.location,
        "urgency": extracted.urgency,
        "priority": _holistic_priority(
            cat.default_priority if cat else extracted.urgency,
            sentiment=extracted.sentiment,
            affected_scope=extracted.affected_scope,
        ),
        "sentiment": extracted.sentiment,
        "affected_scope": extracted.affected_scope,
        "confidence": conf,
        "confidence_level": conf_level,
        "missing_information": extracted.missing_information,
        "sensitive": bool(cat.sensitive) if cat else False,
        "identity_hiding": bool(cat.identity_hiding) if cat else False,
        "auto_resolution_allowed": bool(cat.auto_resolution_allowed) if cat else False,
        "sla_days": cat.sla_days if cat else None,
        "prompt_injection_detected": guard.detected,
        "prompt_injection_triggers": guard.triggers,
        "pending_audit_events": (
            list(state.get("pending_audit_events", []))
            + (
                [
                    {
                        "actor_type": "POLICY_ENGINE",
                        "actor_name": "prompt-injection-guard",
                        "model_name": meta.model_name,
                        "action": "PROMPT_INJECTION_BLOCKED",
                        "output_summary": guard.security_note,
                        "confidence": conf,
                        "policy_result": "BLOCKED_INJECTION",
                        "tool_name": "prompt_guard",
                        "tool_result": ",".join(guard.triggers),
                    }
                ]
                if guard.detected
                else []
            )
        ),
        "concise_rationale": extracted.concise_rationale,
        "llm_mode": meta.llm_mode,
        "model_name": meta.model_name,
        "token_usage": token_usage,
        "trace_id": trace.trace_id,
        "status": "DRAFT",
    }


def structured_validation_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 2: Validate structured fields, confidence contract, and DB category existence."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    span_name = (
        "post_confirmation_validation"
        if state.get("status") not in {None, "", "DRAFT"}
        else "structured_output_validation"
    )
    with trace.observe_step(
        span_name,
        as_type="guardrail",
        input_data={
            "category_id": state.get("category_id"),
            "confidence": state.get("confidence_override")
            if "confidence_override" in state
            else state.get("confidence"),
            "missing_information": state.get("missing_information", []),
            "citizen_confirmed": bool(state.get("citizen_confirmed", False)),
        },
    ) as step:
        errors = list(state.get("errors", []))
        raw_conf = (
            state["confidence_override"]
            if "confidence_override" in state
            else state.get("confidence")
        )
        conf, conf_level = evaluate_confidence(raw_conf)

        cat: CategoryMaster | None = (
            db_session.get(CategoryMaster, state["category_id"])
            if state.get("category_id")
            else None
        )
        if state.get("category_id") and cat is None:
            errors.append(
                f"Invalid category_id {state.get('category_id')} not in category_master."
            )

        if conf_level == "INVALID":
            errors.append("Confidence is missing, malformed, or out of [0, 1] range.")

        resolved_priority = _holistic_priority(
            cat.default_priority if cat else state.get("priority", "MEDIUM"),
            sentiment=state.get("sentiment", "CONCERNED"),
            affected_scope=state.get("affected_scope", "LOCALITY"),
        )

        ml_pred = predict_sensitivity_any(
            str(state.get("original_text") or ""),
            str(state.get("description") or ""),
            settings=cfg,
        )
        ml_flagged = bool(ml_pred.model_loaded and ml_pred.is_sensitive)
        is_sensitive = (bool(cat.sensitive) if cat else False) or ml_flagged
        auto_res = bool(cat.auto_resolution_allowed) if (cat and not ml_flagged) else False
        next_status = "AWAITING_CONFIRMATION" if not state.get("citizen_confirmed") else "CONFIRMED"

        dept_out = cat.responsible_department_id if cat else state.get("department_id")
        eff_sla_days = cat.sla_days if cat else state.get("sla_days")

        step.set_result(
            output_data={
                "valid_category": cat is not None,
                "confidence": conf,
                "confidence_level": conf_level,
                "sensitive": is_sensitive,
                "ml_sensitive_flagged": ml_flagged,
                "auto_resolution_allowed": auto_res,
                "department_id": dept_out,
                "sla_days": eff_sla_days,
                "priority": resolved_priority,
                "error_count": len(errors),
                "next_status": next_status,
            },
            attributes={
                "valid_category": cat is not None,
                "confidence": conf,
                "confidence_level": conf_level,
                "missing_information": state.get("missing_information", []),
                "error_count": len(errors),
            },
        )

    return {
        **state,
        "confidence": conf,
        "confidence_level": conf_level,
        "subcategory": cat.subcategory if cat else state.get("subcategory"),
        "sensitive": is_sensitive,
        "identity_hiding": bool(cat.identity_hiding) if cat else False,
        "auto_resolution_allowed": auto_res,
        "ml_sensitive_flagged": ml_flagged,
        "department_id": dept_out,
        "sla_days": eff_sla_days,
        "priority": resolved_priority,
        "errors": errors,
        "status": next_status,
    }


def _apply_citizen_resume_edits(
    session: Session, state: GrievanceState, resume_payload: dict[str, Any]
) -> GrievanceState:
    """Merge citizen confirmation updates/edits back into GrievanceState cleanly."""
    updated: GrievanceState = {**state}
    if resume_payload.get("submitted_at_override"):
        updated["submission_date"] = str(resume_payload["submitted_at_override"])
    if resume_payload.get("description"):
        updated["description"] = str(resume_payload["description"])
    if resume_payload.get("category_id"):
        updated["category_id"] = str(resume_payload["category_id"])
    if resume_payload.get("subcategory"):
        updated["subcategory"] = str(resume_payload["subcategory"])
    if resume_payload.get("location") is not None:
        loc_str = str(resume_payload["location"])
        updated["location"] = loc_str
        if resume_payload.get("taluka") is None and resume_payload.get("locality") is None:
            parsed_tal, parsed_loc, parsed_fmt = extract_location_components(session, loc_str)
            if parsed_tal is not None:
                updated["taluka"] = parsed_tal
            if parsed_loc is not None:
                updated["locality"] = parsed_loc
            if parsed_fmt is not None:
                updated["location"] = parsed_fmt
    if resume_payload.get("taluka") is not None:
        updated["taluka"] = str(resume_payload["taluka"])
    if resume_payload.get("locality") is not None:
        updated["locality"] = str(resume_payload["locality"])
    if resume_payload.get("urgency"):
        updated["urgency"] = str(resume_payload["urgency"])
    if "citizen_confirmed" in resume_payload:
        updated["citizen_confirmed"] = bool(resume_payload["citizen_confirmed"])
    if "disputed" in resume_payload:
        updated["disputed"] = bool(resume_payload["disputed"])
    if "confidence_override" in resume_payload:
        updated["confidence_override"] = resume_payload["confidence_override"]
    return updated


def citizen_confirmation_node(
    state: GrievanceState,
    config: RunnableConfig,
    *,
    session: Session | None = None,
    settings: Settings | None = None,
) -> GrievanceState:
    """Node 3: Native LangGraph interrupt() for citizen confirmation, then post-edit sync."""
    db_session, cfg = resolve_node_runtime(config, session=session, settings=settings)
    resume_data = interrupt(
        {
            "thread_id": state["thread_id"],
            "grievance_id": state["grievance_id"],
            "category_id": state.get("category_id"),
            "confidence_level": state.get("confidence_level"),
            "confirmation_required": True,
        }
    )

    trace = TraceSession.load_or_create(
        grievance_id=state["grievance_id"],
        trace_id=state.get("trace_id"),
        settings=cfg,
    )
    with trace.observe_step("citizen_confirmation", as_type="span") as step:
        prev_description = (state.get("description") or "").strip()
        working_state = (
            _apply_citizen_resume_edits(db_session, state, resume_data)
            if isinstance(resume_data, dict)
            else dict(state)
        )

        edited_desc = (
            str(resume_data.get("description") or "").strip()
            if isinstance(resume_data, dict)
            else ""
        )
        has_explicit_category = bool(
            isinstance(resume_data, dict) and resume_data.get("category_id")
        )
        skip_llm_recheck = {
            "qwen",
            "gemini",
            "qwen_failure_human_review",
            "gemini_failure_human_review",
        }
        if (
            edited_desc
            and edited_desc != prev_description
            and not has_explicit_category
            and working_state.get("llm_mode") not in skip_llm_recheck
            and cfg.active_llm_mode not in {"qwen", "gemini"}
        ):
            re_input: GrievanceState = {**working_state, "original_text": edited_desc}
            reextracted = intake_node(re_input, config, session=db_session, settings=cfg)
            working_state = {
                **reextracted,
                "original_text": working_state["original_text"],
                "description": edited_desc,
            }
            if isinstance(resume_data, dict):
                if resume_data.get("location") is not None:
                    working_state["location"] = working_state.get("location")
                if resume_data.get("taluka") is not None:
                    working_state["taluka"] = str(resume_data["taluka"])
                if resume_data.get("locality") is not None:
                    working_state["locality"] = str(resume_data["locality"])
                if resume_data.get("urgency"):
                    working_state["urgency"] = str(resume_data["urgency"])

        # Re-validate after citizen confirmation/edits so category & confidence stay synchronized
        working_state = structured_validation_node(
            working_state, config, session=db_session, settings=cfg
        )

        confirmed = bool(working_state.get("citizen_confirmed", False))
        pending_audits = list(working_state.get("pending_audit_events", []))
        if confirmed:
            pending_audits.append(
                {
                    "actor_type": "CITIZEN",
                    "actor_name": working_state.get("citizen_id", "demo-citizen"),
                    "action": "CITIZEN_CONFIRMATION",
                    "output_summary": (
                        f"Citizen confirmed draft under {working_state.get('category_id')} "
                        f"(confidence={working_state.get('confidence_level')})."
                    ),
                    "confidence": working_state.get("confidence"),
                    "policy_result": "CONFIRMED_FOR_POLICY_CHECK",
                }
            )

        is_protected = bool(
            working_state.get("sensitive")
            or working_state.get("identity_hiding")
            or working_state.get("ml_sensitive_flagged")
        )
        edited_fields = (
            [
                k
                for k in (
                    "description",
                    "category_id",
                    "subcategory",
                    "location",
                    "taluka",
                    "locality",
                    "urgency",
                )
                if resume_data.get(k)
            ]
            if isinstance(resume_data, dict)
            else []
        )
        step.set_result(
            input_data={
                "draft_category_id": state.get("category_id"),
                "citizen_confirmed": confirmed,
                "disputed": bool(working_state.get("disputed", False)),
                "edited_fields": edited_fields,
            },
            output_data={
                "category_id": working_state.get("category_id"),
                "department_id": working_state.get("department_id"),
                "location": "[PROTECTED]" if is_protected else working_state.get("location"),
                "confidence": working_state.get("confidence"),
                "confidence_level": working_state.get("confidence_level"),
                "citizen_confirmed": confirmed,
            },
            attributes={"citizen_confirmed": confirmed},
        )

    return {
        **working_state,
        "citizen_confirmed": confirmed,
        "pending_audit_events": pending_audits,
    }
