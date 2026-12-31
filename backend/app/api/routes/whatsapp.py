"""Twilio WhatsApp webhook, status, and admin test endpoints."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.session import get_db, system_rls_context
from backend.app.security.auth import ActorContext, get_actor_context, require_admin
from backend.app.services.whatsapp import (
    build_twiml_reply,
    handle_inbound_whatsapp,
    send_whatsapp_message,
    verify_twilio_signature,
)

logger = logging.getLogger(__name__)
router = APIRouter(tags=["whatsapp"])


class WhatsAppTestRequest(BaseModel):
    to: str = Field(..., min_length=8, max_length=32, description="E.164 phone or whatsapp:+91...")
    message: str = Field(
        default="Hello from Sutra AI! Your Twilio WhatsApp integration is working.",
        min_length=1,
        max_length=1000,
    )


@router.get("/api/whatsapp/status")
def whatsapp_status() -> dict[str, Any]:
    """Return non-secret WhatsApp integration configuration status."""
    cfg = get_settings()
    return {
        "provider": cfg.active_whatsapp_mode,
        "configured": cfg.active_whatsapp_mode != "disabled",
        "from_number": cfg.twilio_whatsapp_from if cfg.active_whatsapp_mode == "twilio" else None,
        "default_recipients_configured": bool(cfg.whatsapp_default_recipient.strip()),
        "signature_verification": bool(cfg.whatsapp_verify_signature),
        "webhook_path": "/api/webhooks/whatsapp",
    }


@router.post("/api/whatsapp/test")
def test_outbound_whatsapp(
    payload: WhatsAppTestRequest,
    actor: ActorContext = Depends(get_actor_context),
) -> dict[str, Any]:
    """Admin-only smoke test for sending an outbound WhatsApp message."""
    require_admin(actor)
    res = send_whatsapp_message(to_number=payload.to, body=payload.message, settings=get_settings())
    if res.get("status") == "FAILED":
        raise HTTPException(status_code=502, detail=res.get("error") or "WhatsApp send failed.")
    return res


@router.post("/api/webhooks/whatsapp")
async def twilio_whatsapp_webhook(
    request: Request,
    db: Session = Depends(get_db),
) -> Response:
    """Inbound Twilio WhatsApp webhook (HELP, TRACK GRV-..., or file a real grievance)."""
    cfg = get_settings()
    form_data = await request.form()
    params = {str(k): str(v) for k, v in form_data.items()}

    if cfg.active_whatsapp_mode == "twilio" and cfg.whatsapp_verify_signature:
        sig = request.headers.get("X-Twilio-Signature", "")
        # Support reverse-proxy public HTTPS URL reconstruction (Render / Railway / ngrok).
        proto = request.headers.get("x-forwarded-proto", request.url.scheme)
        host = request.headers.get("x-forwarded-host", request.url.netloc)
        public_url = f"{proto}://{host}{request.url.path}"
        if not verify_twilio_signature(
            url=public_url,
            params=params,
            signature=sig,
            auth_token=cfg.twilio_auth_token.strip(),
        ):
            logger.warning("Rejected WhatsApp webhook with invalid X-Twilio-Signature.")
            raise HTTPException(status_code=403, detail="Invalid Twilio signature.")

    from_number = params.get("From", "")
    body_text = params.get("Body", "")
    try:
        with system_rls_context(db):
            reply_text = handle_inbound_whatsapp(
                db,
                from_number=from_number,
                body_text=body_text,
                settings=cfg,
            )
    except Exception as exc:
        logger.exception("Inbound WhatsApp webhook error: %s", exc)
        reply_text = (
            "Sorry, Sutra AI could not process your request right now. "
            "Please try again shortly or submit on the Sutra AI web portal."
        )

    return Response(content=build_twiml_reply(reply_text), media_type="application/xml")
