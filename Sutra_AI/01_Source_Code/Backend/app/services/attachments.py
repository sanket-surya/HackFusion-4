"""Validated multipart evidence storage, scanning, and protected-record redaction."""

from __future__ import annotations

import re
from pathlib import Path, PurePosixPath, PureWindowsPath
from uuid import uuid4

from fastapi import HTTPException, UploadFile
from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.config import Settings, get_settings
from backend.app.db.models import Attachment, Grievance
from backend.app.schemas.grievance import AttachmentOut
from backend.app.security.auth import ActorContext, can_view_sensitive
from backend.app.services.audit import append_audit_event

MAX_ATTACHMENT_BYTES = 5 * 1024 * 1024  # 5 MiB hard ceiling

_DISALLOWED_DECLARED_MIMES = {
    "image/svg+xml",
    "text/html",
    "application/xhtml+xml",
    "application/javascript",
    "text/javascript",
    "application/x-msdownload",
    "application/x-dosexec",
    "application/x-executable",
    "application/zip",
}

_EXT_TO_MIME = {
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".gif": "image/gif",
    ".pdf": "application/pdf",
    ".txt": "text/plain",
}

_ACTIVE_CONTENT_PREFIXES = (
    b"<!doctype",
    b"<html",
    b"<svg",
    b"<script",
    b"<?xml",
    b"mz",
    b"\x7felf",
    b"#!",
)


def _attachments_root(settings: Settings | None = None) -> Path:
    cfg = settings or get_settings()
    return (cfg.resolved_local_data_dir / "attachments").resolve()


def _sanitize_filename(raw_name: str | None) -> str:
    """Strip directory paths and unsafe filesystem characters from an uploaded filename."""
    candidate = (raw_name or "").strip()
    candidate = PureWindowsPath(candidate).name
    candidate = PurePosixPath(candidate).name
    cleaned = re.sub(r'[\x00-\x1f<>:"/\\|?*]+', "_", candidate).strip(". ")
    if not cleaned:
        return "evidence.bin"
    return cleaned[:200]


def _resolve_safe_storage_path(storage_ref: str, settings: Settings | None = None) -> Path:
    """Resolve an attachment storage path inside attachments_root, blocking traversal."""
    root = _attachments_root(settings)
    target = (root / storage_ref).resolve()
    if not target.is_relative_to(root):
        raise HTTPException(status_code=403, detail="Invalid attachment storage path.")
    return target


def _detect_and_validate_attachment(
    *,
    filename: str,
    declared_mime: str | None,
    payload: bytes,
) -> tuple[str, str]:
    """Validate payload bytes against safe allowlisted MIME/magic signatures."""
    if not payload:
        raise HTTPException(status_code=400, detail="Uploaded attachment file is empty.")
    if len(payload) > MAX_ATTACHMENT_BYTES:
        max_mib = MAX_ATTACHMENT_BYTES // (1024 * 1024)
        raise HTTPException(
            status_code=413,
            detail=f"Attachment exceeds maximum allowed size of {max_mib} MiB.",
        )

    declared = (declared_mime or "").split(";", 1)[0].strip().lower()
    if declared in _DISALLOWED_DECLARED_MIMES:
        raise HTTPException(
            status_code=415,
            detail=f"Unsupported or unsafe attachment content type: {declared}.",
        )

    ext = Path(filename).suffix.lower()
    if payload.startswith(b"\x89PNG\r\n\x1a\n"):
        detected_mime, canonical_ext = "image/png", ".png"
    elif payload.startswith(b"\xff\xd8\xff"):
        detected_mime, canonical_ext = "image/jpeg", ".jpg"
    elif payload.startswith((b"GIF87a", b"GIF89a")):
        detected_mime, canonical_ext = "image/gif", ".gif"
    elif len(payload) >= 12 and payload[:4] == b"RIFF" and payload[8:12] == b"WEBP":
        detected_mime, canonical_ext = "image/webp", ".webp"
    elif payload.startswith(b"%PDF-"):
        detected_mime, canonical_ext = "application/pdf", ".pdf"
    else:
        head_lower = payload[:256].lstrip().lower()
        if b"\x00" in payload or head_lower.startswith(_ACTIVE_CONTENT_PREFIXES):
            raise HTTPException(
                status_code=415,
                detail="Disallowed or potentially active file signature detected.",
            )
        if ext not in {".txt", ""} and declared not in {"text/plain", ""}:
            raise HTTPException(
                status_code=415,
                detail="Only PNG, JPG, WEBP, GIF, PDF, or plain-text (.txt) evidence is supported.",
            )
        try:
            payload.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise HTTPException(
                status_code=415,
                detail="File content does not match a valid image, PDF, or UTF-8 text document.",
            ) from exc
        detected_mime, canonical_ext = "text/plain", ".txt"

    if ext in _EXT_TO_MIME and _EXT_TO_MIME[ext] != detected_mime:
        raise HTTPException(
            status_code=415,
            detail=(
                f"Filename extension {ext} does not match detected file type {detected_mime}."
            ),
        )
    if (
        declared
        and declared != "application/octet-stream"
        and declared != detected_mime
        and not (declared == "image/jpg" and detected_mime == "image/jpeg")
    ):
        raise HTTPException(
            status_code=415,
            detail=f"Declared Content-Type {declared} does not match detected {detected_mime}.",
        )

    return detected_mime, canonical_ext


def can_upload_attachment(actor: ActorContext, grievance: Grievance) -> bool:
    """Permit grievance owner (authenticated or submitting demo actor) and officers/admins."""
    role = actor.role.strip().lower()
    if role in {"officer", "admin"}:
        return True
    return bool(grievance.citizen_id and actor.user_id == grievance.citizen_id)


def serialize_attachment(
    attachment: Attachment,
    *,
    grievance: Grievance,
    actor: ActorContext,
    settings: Settings | None = None,
) -> AttachmentOut:
    """Serialize Attachment metadata, redacting filename and download URL on restricted views."""
    protected = bool(grievance.sensitive or grievance.identity_hiding or attachment.redacted)
    if protected and not can_view_sensitive(actor, citizen_id=grievance.citizen_id):
        return AttachmentOut(
            id=attachment.id,
            grievance_id=attachment.grievance_id,
            filename="[REDACTED PROTECTED EVIDENCE]",
            mime_type="application/octet-stream",
            size_bytes=None,
            redacted=True,
            redacted_for_viewer=True,
            download_url=None,
            created_at=attachment.created_at,
        )

    size_bytes: int | None = None
    try:
        path = _resolve_safe_storage_path(attachment.storage_ref, settings)
        if path.is_file():
            size_bytes = path.stat().st_size
    except HTTPException:
        size_bytes = None

    return AttachmentOut(
        id=attachment.id,
        grievance_id=attachment.grievance_id,
        filename=attachment.filename,
        mime_type=attachment.mime_type,
        size_bytes=size_bytes,
        redacted=attachment.redacted,
        redacted_for_viewer=False,
        download_url=f"/api/grievances/{attachment.grievance_id}/attachments/{attachment.id}",
        evidence_role=attachment.evidence_role,
        sha256_hash=attachment.sha256_hash,
        captured_at=attachment.captured_at,
        gps_lat=attachment.gps_lat,
        gps_lon=attachment.gps_lon,
        width=attachment.width,
        height=attachment.height,
        created_at=attachment.created_at,
    )


async def store_grievance_attachment(
    db: Session,
    *,
    grievance: Grievance,
    upload: UploadFile,
    actor: ActorContext,
    settings: Settings | None = None,
    evidence_role: str = "citizen",
    captured_at: str | None = None,
    gps_lat: float | None = None,
    gps_lon: float | None = None,
) -> AttachmentOut:
    """Validate, persist locally, record Attachment metadata, and emit an audit event."""
    if not can_upload_attachment(actor, grievance):
        raise HTTPException(
            status_code=403,
            detail="Only the grievance reporter or an authorised officer may upload evidence.",
        )

    raw_bytes = await upload.read(MAX_ATTACHMENT_BYTES + 1)
    safe_name = _sanitize_filename(upload.filename)
    detected_mime, canonical_ext = _detect_and_validate_attachment(
        filename=safe_name,
        declared_mime=upload.content_type,
        payload=raw_bytes,
    )
    if not Path(safe_name).suffix:
        safe_name = f"{safe_name}{canonical_ext}"

    cfg = settings or get_settings()
    att_id = f"ATT-{uuid4().hex[:12]}"
    safe_gid = re.sub(r"[^A-Za-z0-9_-]", "_", grievance.grievance_id)
    storage_ref = f"{safe_gid}/{att_id}{canonical_ext}"
    dest_path = _resolve_safe_storage_path(storage_ref, cfg)
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(raw_bytes)

    import hashlib

    explicit_meta: dict[str, object] = {}
    if captured_at:
        explicit_meta["captured_at"] = captured_at
    if gps_lat is not None:
        explicit_meta["gps_lat"] = gps_lat
    if gps_lon is not None:
        explicit_meta["gps_lon"] = gps_lon

    features: dict[str, object] = {
        "sha256_hash": hashlib.sha256(raw_bytes).hexdigest(),
        "perceptual_hash": None,
        "captured_at": None,
        "gps_lat": gps_lat,
        "gps_lon": gps_lon,
        "width": None,
        "height": None,
        "exif_metadata": explicit_meta,
    }
    norm_role = (evidence_role or "citizen").strip().lower()
    if norm_role not in {"citizen", "before", "after", "inspection"}:
        norm_role = "citizen"

    is_protected = bool(grievance.sensitive or grievance.identity_hiding)
    record = Attachment(
        id=att_id,
        grievance_id=grievance.grievance_id,
        filename=safe_name,
        mime_type=detected_mime,
        storage_ref=storage_ref,
        redacted=is_protected,
        sha256_hash=features["sha256_hash"],
        perceptual_hash=features["perceptual_hash"],
        evidence_role=norm_role,
        captured_at=features["captured_at"],
        gps_lat=features["gps_lat"],
        gps_lon=features["gps_lon"],
        width=features["width"],
        height=features["height"],
        exif_metadata=features["exif_metadata"],
    )
    db.add(record)
    db.flush()

    actor_type = "OFFICER" if actor.role.strip().lower() in {"officer", "admin"} else "CITIZEN"
    audit_filename = "[REDACTED PROTECTED EVIDENCE]" if is_protected else safe_name
    append_audit_event(
        db,
        grievance=grievance,
        grievance_id=grievance.grievance_id,
        actor_type=actor_type,
        actor_name=actor.user_id,
        action="ATTACHMENT_UPLOADED",
        output_summary=(
            f"Uploaded {detected_mime} evidence ({len(raw_bytes)} bytes): {audit_filename}"
        ),
        confidence=grievance.confidence,
        policy_result=grievance.policy_decision,
    )
    db.commit()
    db.refresh(record)
    return serialize_attachment(record, grievance=grievance, actor=actor, settings=cfg)


def list_grievance_attachments(
    db: Session,
    *,
    grievance: Grievance,
    actor: ActorContext,
    settings: Settings | None = None,
) -> list[AttachmentOut]:
    """List attachments for a grievance with role/protection redaction applied."""
    rows = db.scalars(
        select(Attachment)
        .where(Attachment.grievance_id == grievance.grievance_id)
        .order_by(Attachment.created_at.asc())
    ).all()
    return [
        serialize_attachment(att, grievance=grievance, actor=actor, settings=settings)
        for att in rows
    ]


def load_attachment_content(
    db: Session,
    *,
    grievance: Grievance,
    attachment_id: str,
    actor: ActorContext,
    settings: Settings | None = None,
) -> tuple[bytes, str, str]:
    """Return raw attachment bytes after enforcing protected-record authorization."""
    att = db.get(Attachment, attachment_id)
    if att is None or att.grievance_id != grievance.grievance_id:
        raise HTTPException(
            status_code=404,
            detail=f"Attachment {attachment_id} not found for grievance {grievance.grievance_id}.",
        )
    protected = bool(grievance.sensitive or grievance.identity_hiding or att.redacted)
    if protected and not can_view_sensitive(actor, citizen_id=grievance.citizen_id):
        raise HTTPException(
            status_code=403,
            detail="Protected grievance evidence is restricted to the reporter or officers.",
        )

    file_path = _resolve_safe_storage_path(att.storage_ref, settings)
    if not file_path.is_file():
        raise HTTPException(status_code=404, detail="Stored attachment file is missing.")
    return file_path.read_bytes(), att.mime_type, att.filename
