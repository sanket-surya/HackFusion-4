"""Extensions 01 & 02: Zero-restart policy snapshots (V1-V4) and security guardrails."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import CategoryMaster, PolicySnapshot, SecurityEvent
from backend.app.security.auth import ActorContext
from backend.app.security.prompt_guard import inspect_for_prompt_injection
from backend.app.services.audit import append_audit_event
from backend.app.services.cache import get_cache
from backend.app.services.policy_loader import load_policy_bundle_summary, lookup_local_rule

DEFAULT_SNAPSHOTS: list[dict[str, Any]] = [
    {
        "version": "V1",
        "label": "Baseline Civic Policy V1",
        "description": "Original 7-day baseline review window; description & location required.",
        "rules_json": {
            "required_fields": ["description", "location"],
            "sla_multiplier": 1.0,
            "auto_route_confidence_min": 0.85,
            "sensitive_auto_resolution_allowed": False,
        },
        "is_active": False,
    },
    {
        "version": "V2",
        "label": "Landmark & Faster Triage V2",
        "description": "Requires nearby landmark and enforces stricter road/water SLA multiplier.",
        "rules_json": {
            "required_fields": ["description", "location", "landmark"],
            "sla_multiplier": 0.85,
            "auto_route_confidence_min": 0.85,
            "sensitive_auto_resolution_allowed": False,
        },
        "is_active": True,
    },
    {
        "version": "V3",
        "label": "Multi-Service & Dynamic Routing V3",
        "description": (
            "Expands dynamic services (7/12, EV, civic utilities) with contact preference."
        ),
        "rules_json": {
            "required_fields": ["description", "location", "landmark", "contact_preference"],
            "sla_multiplier": 0.85,
            "auto_route_confidence_min": 0.82,
            "sensitive_auto_resolution_allowed": False,
        },
        "is_active": False,
    },
    {
        "version": "V4",
        "label": "Strict Audit & Human-in-Loop V4",
        "description": "Highest confidence bar; mandatory landmark, verification, and audit trail.",
        "rules_json": {
            "required_fields": ["description", "location", "landmark", "evidence_check"],
            "sla_multiplier": 0.75,
            "auto_route_confidence_min": 0.90,
            "sensitive_auto_resolution_allowed": False,
        },
        "is_active": False,
    },
]

TOOL_ROLE_MATRIX: dict[str, frozenset[str]] = {
    "submit_grievance": frozenset({"citizen", "officer", "admin"}),
    "track_own_grievance": frozenset({"citizen", "officer", "officer_basic", "admin"}),
    "assign_department": frozenset({"officer", "admin"}),
    "resolve_grievance": frozenset({"officer", "admin"}),
    "create_work_order": frozenset({"officer", "admin"}),
    "view_sensitive_case": frozenset({"officer", "admin"}),
    "activate_policy": frozenset({"admin"}),
    "manage_users": frozenset({"admin"}),
    "register_department": frozenset({"admin"}),
}


def ensure_default_policy_snapshots(db: Session, *, refresh_metadata: bool = False) -> None:
    """Seed V1-V4 policy snapshots enriched with exact data/policy_updates/ CSV metadata."""
    all_rows = {s.version: s for s in db.scalars(select(PolicySnapshot)).all()}
    if not refresh_metadata and all(
        spec["version"] in all_rows
        and "department_count" in (all_rows[spec["version"]].rules_json or {})
        for spec in DEFAULT_SNAPSHOTS
    ):
        return
    any_active = any(s.is_active for s in all_rows.values())
    changed = False
    for spec in DEFAULT_SNAPSHOTS:
        ver = spec["version"]
        rules = dict(spec["rules_json"])
        bundle = load_policy_bundle_summary(ver) if ver in {"V2", "V3", "V4"} else None
        if bundle is not None:
            rules.update({
                "source_dir": bundle["source_dir"],
                "department_count": bundle["department_count"],
                "category_count": bundle["category_count"],
                "field_count": bundle["field_count"],
                "local_rule_count": bundle["local_rule_count"],
                "policy_case_count": bundle["policy_case_count"],
                "required_fields": bundle["required_fields"],
                "has_evidence_mode": bundle["has_evidence_mode"],
                "has_escalation_hours": bundle["has_escalation_hours"],
            })
        elif ver == "V1":
            rules.update({
                "source_dir": "root CSVs (baseline V1)",
                "department_count": 20,
                "category_count": 30,
                "field_count": 2,
                "local_rule_count": 0,
                "policy_case_count": 800,
            })

        if ver not in all_rows:
            db.add(
                PolicySnapshot(
                    version=ver,
                    label=spec["label"],
                    description=spec["description"],
                    rules_json=rules,
                    is_active=bool(spec["is_active"]) and not any_active,
                    activated_by="SYSTEM_SEED" if (spec["is_active"] and not any_active) else None,
                    activated_at=(
                        datetime.now(UTC) if (spec["is_active"] and not any_active) else None
                    ),
                )
            )
            changed = True
        elif refresh_metadata or "department_count" not in (all_rows[ver].rules_json or {}):
            all_rows[ver].rules_json = rules
            changed = True
    if changed:
        db.commit()


def list_policy_snapshots(db: Session) -> list[PolicySnapshot]:
    ensure_default_policy_snapshots(db)
    return list(db.scalars(select(PolicySnapshot).order_by(PolicySnapshot.version)).all())


def list_policy_snapshots_cached(db: Session) -> list[dict[str, Any]]:
    """Return cached serialized V1-V4 snapshots; invalidated instantly on activate/rollback."""
    db_scope = str(db.get_bind().url) if db.get_bind() is not None else "default"
    cache_key = f"policies:list:{db_scope}"

    def _load() -> list[dict[str, Any]]:
        return [
            {
                "version": s.version,
                "label": s.label,
                "description": s.description,
                "rules_json": s.rules_json,
                "is_active": s.is_active,
                "activated_by": s.activated_by,
                "activated_at": s.activated_at.isoformat() if s.activated_at else None,
            }
            for s in list_policy_snapshots(db)
        ]

    return get_cache().get_or_compute(cache_key, ttl_seconds=300, compute=_load)


def get_active_policy_snapshot(db: Session) -> PolicySnapshot:
    ensure_default_policy_snapshots(db)
    active = db.scalars(
        select(PolicySnapshot).where(PolicySnapshot.is_active.is_(True))
    ).first()
    if active is not None:
        return active
    fallback = db.get(PolicySnapshot, "V2") or db.scalars(select(PolicySnapshot)).first()
    assert fallback is not None  # noqa: S101
    return fallback


def activate_policy_snapshot(
    db: Session,
    *,
    version: str,
    actor: ActorContext,
    action_label: str = "POLICY_SNAPSHOT_ACTIVATED",
) -> PolicySnapshot:
    """Activate or roll back to a versioned policy snapshot without restart."""
    ver = version.strip().upper()
    snaps = {s.version: s for s in db.scalars(select(PolicySnapshot)).all()}
    if ver not in snaps:
        ensure_default_policy_snapshots(db)
        snaps = {s.version: s for s in db.scalars(select(PolicySnapshot)).all()}
    target = snaps.get(ver)
    if target is None:
        raise LookupError(f"Policy snapshot '{ver}' not found.")
    for snap in snaps.values():
        snap.is_active = snap.version == ver
    target.activated_by = actor.user_id
    target.activated_at = datetime.now(UTC)
    append_audit_event(
        db,
        grievance_id="POLICY-SYS",
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action=action_label,
        output_summary=f"Policy snapshot {ver} ({target.label}) set active.",
        policy_result=f"ACTIVE:{ver}",
        tool_name="activate_policy_snapshot",
    )
    db.commit()
    db.refresh(target)
    get_cache().invalidate_prefix("policies:")
    get_cache().invalidate_prefix("catalog:")
    get_cache().invalidate_prefix("intake:categories:")
    return target


def evaluate_policy_snapshot(
    db: Session,
    *,
    category_id: str | None = None,
    taluka: str | None = None,
    confidence: float | None = None,
    version: str | None = None,
) -> dict[str, Any]:
    """Evaluate a grievance draft consistently against active/specified snapshot & local_rules."""
    snap = (
        db.get(PolicySnapshot, version.strip().upper())
        if version
        else get_active_policy_snapshot(db)
    )
    if snap is None:
        raise LookupError(f"Policy snapshot '{version}' not found.")
    rules = snap.rules_json or {}
    cat = db.get(CategoryMaster, category_id.strip().upper()) if category_id else None
    is_sensitive = bool(cat and (cat.sensitive or cat.identity_hiding))
    base_sla = int(cat.sla_days) if cat else 5
    local_rule = lookup_local_rule(snap.version, category_id=category_id, taluka=taluka)
    mult = float(rules.get("sla_multiplier", 1.0))
    effective_sla = (
        local_rule["sla_days"]
        if (local_rule and local_rule["sla_days"] > 0)
        else max(1, round(base_sla * mult))
    )
    effective_dept = (
        local_rule["department_id"]
        if (local_rule and local_rule["department_id"])
        else (cat.responsible_department_id if cat else None)
    )
    min_conf = float(rules.get("auto_route_confidence_min", 0.85))
    conf_ok = confidence is not None and confidence >= min_conf
    rule_review = bool(local_rule and local_rule["require_review"])
    auto_ok = bool(
        not is_sensitive
        and not rule_review
        and cat
        and cat.auto_resolution_allowed
        and conf_ok
        and rules.get("sensitive_auto_resolution_allowed", False) is False
    )
    return {
        "policy_version": snap.version,
        "label": snap.label,
        "required_fields": rules.get("required_fields", ["description", "location"]),
        "department_id": effective_dept,
        "base_sla_days": base_sla,
        "effective_sla_days": effective_sla,
        "local_rule_matched": local_rule is not None,
        "local_rule": local_rule,
        "auto_route_confidence_min": min_conf,
        "sensitive": is_sensitive,
        "auto_resolution_allowed": auto_ok,
        "human_review_required": is_sensitive or rule_review or not conf_ok,
    }


def record_security_event(
    db: Session,
    *,
    event_type: str,
    severity: str = "HIGH",
    actor: ActorContext | None = None,
    grievance_id: str | None = None,
    triggers: list[str] | None = None,
    action_taken: str = "BLOCKED",
    summary: str = "",
) -> SecurityEvent:
    ev = SecurityEvent(
        id=f"SEC-{uuid4().hex[:12].upper()}",
        event_type=event_type.strip().upper(),
        severity=severity.strip().upper(),
        actor_user_id=actor.user_id if actor else None,
        actor_role=actor.role if actor else None,
        grievance_id=grievance_id,
        triggers_json=list(triggers or []),
        action_taken=action_taken,
        summary=summary[:500],
    )
    db.add(ev)
    db.commit()
    db.refresh(ev)
    return ev


def check_and_log_prompt_safety(
    db: Session,
    *,
    text: str,
    actor: ActorContext | None = None,
    grievance_id: str | None = None,
) -> dict[str, Any]:
    """Run prompt-injection guard and persist any detected adversarial attempt."""
    report = inspect_for_prompt_injection(text)
    event_id = None
    if report.detected:
        ev = record_security_event(
            db,
            event_type="PROMPT_INJECTION",
            severity="HIGH",
            actor=actor,
            grievance_id=grievance_id,
            triggers=report.triggers,
            action_taken="NEUTRALIZED",
            summary=report.security_note,
        )
        event_id = ev.id
    return {
        "detected": report.detected,
        "triggers": report.triggers,
        "sanitized_text": report.sanitized_text,
        "security_note": report.security_note,
        "security_event_id": event_id,
    }


def validate_tool_permission(
    db: Session,
    *,
    actor: ActorContext,
    tool_name: str,
    prompt_text: str | None = None,
) -> dict[str, Any]:
    """Validate backend tool permission independently of AI output and log violations."""
    name = tool_name.strip().lower()
    allowed_roles = TOOL_ROLE_MATRIX.get(name)
    if allowed_roles is None:
        ev = record_security_event(
            db,
            event_type="UNAUTHORIZED_TOOL",
            severity="MEDIUM",
            actor=actor,
            triggers=["unknown_tool"],
            action_taken="BLOCKED",
            summary=f"Rejected unknown tool request '{name}' by role '{actor.role}'.",
        )
        return {"allowed": False, "tool_name": name, "reason": "Unknown tool.", "event_id": ev.id}

    if actor.role not in allowed_roles:
        ev = record_security_event(
            db,
            event_type="PRIVILEGE_ESCALATION",
            severity="HIGH",
            actor=actor,
            triggers=[f"role:{actor.role}", f"tool:{name}"],
            action_taken="BLOCKED",
            summary=f"Blocked role '{actor.role}' from executing '{name}'.",
        )
        return {
            "allowed": False,
            "tool_name": name,
            "reason": f"Role '{actor.role}' is not authorized to run '{name}'.",
            "event_id": ev.id,
        }

    inj = check_and_log_prompt_safety(db, text=prompt_text or "", actor=actor)
    if inj["detected"]:
        return {
            "allowed": False,
            "tool_name": name,
            "reason": "Blocked due to prompt-injection directives in input.",
            "triggers": inj["triggers"],
            "event_id": inj["security_event_id"],
        }
    return {"allowed": True, "tool_name": name, "reason": "Authorized.", "event_id": None}
