"""Real-time translation endpoint across English, Marathi, and Hindi."""

from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.models import Grievance
from backend.app.db.session import get_actor_db
from backend.app.security.auth import ActorContext, can_view_sensitive, get_actor_context
from backend.app.services.translation import translate_text

router = APIRouter(prefix="/api", tags=["translation"])


class TranslateRequest(BaseModel):
    text: str = Field(..., min_length=1, max_length=4000)
    target_language: str = Field(..., min_length=2, max_length=16)
    source_language: str | None = Field(default=None, max_length=16)
    grievance_id: str | None = Field(default=None, max_length=64)


class TranslateResponse(BaseModel):
    original_text: str
    translated_text: str
    source_language: str
    target_language: str
    translation_mode: str
    cached: bool
    is_ai_translation: bool
    disclaimer: str


@router.post("/translate", response_model=TranslateResponse)
def translate_complaint_text(
    payload: TranslateRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> TranslateResponse:
    """Translate text cleanly into English, Marathi, or Hindi with privacy & cache protection."""
    if payload.grievance_id:
        row = db.get(Grievance, payload.grievance_id)
        if row is not None and (row.sensitive or row.identity_hiding):
            if not can_view_sensitive(actor, citizen_id=row.citizen_id, allow_basic=False):
                raise HTTPException(
                    status_code=403,
                    detail=(
                        "Translating protected grievance text is restricted "
                        "to authorised officers."
                    ),
                )

    result = translate_text(
        text=payload.text,
        target_language=payload.target_language,
        source_language=payload.source_language,
        settings=get_settings(),
    )
    return TranslateResponse(**result)
