"""Grounded citizen & officer AI chatbot route (`POST /api/chat`)."""

from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field
from sqlalchemy.orm import Session

from backend.app.config import get_settings
from backend.app.db.session import get_actor_db
from backend.app.security.auth import ActorContext, get_actor_context
from backend.app.services.chatbot import run_grounded_chat

router = APIRouter(prefix="/api", tags=["assistant"])


class ChatTurn(BaseModel):
    role: str = Field(..., max_length=16)
    content: str = Field(..., max_length=1000)


class ChatRequest(BaseModel):
    message: str = Field(..., min_length=1, max_length=2000)
    language: str = Field(default="en", max_length=16)
    grievance_id: str | None = Field(default=None, max_length=64)
    history: list[ChatTurn] = Field(default_factory=list, max_length=10)


class ChatCitation(BaseModel):
    id: str
    label: str
    to: str


class ChatResponse(BaseModel):
    reply: str
    language: str
    mode: str
    prompt_injection_detected: bool = False
    citations: list[ChatCitation] = Field(default_factory=list)
    suggested_action: dict[str, Any] | None = None
    suggestions: list[str] = Field(default_factory=list)
    redacted: bool = False
    is_ai_recommendation: bool = True
    disclaimer: str


@router.post("/chat", response_model=ChatResponse)
def chat_assistant(
    payload: ChatRequest,
    actor: ActorContext = Depends(get_actor_context),
    db: Session = Depends(get_actor_db),
) -> ChatResponse:
    """Grounded Read-Only AI Civic Assistant with prompt-injection & RBAC safety."""
    result = run_grounded_chat(
        db,
        message=payload.message,
        language=payload.language,
        grievance_id=payload.grievance_id,
        history=[t.model_dump() for t in payload.history],
        actor=actor,
        settings=get_settings(),
    )
    return ChatResponse(**result)
