"""Idempotently seed 8 realistic SYNTHETIC_DEMO live grievances via LangGraph workflow."""

from __future__ import annotations

from sqlalchemy import select

from backend.app.config import get_settings
from backend.app.db.models import Grievance
from backend.app.db.session import get_session_factory, system_rls_context
from backend.app.graph.workflow import resume_or_submit_grievance
from backend.app.schemas.grievance import GrievanceSubmitRequest
from backend.app.security.auth import ActorContext

_DEMO_CASES: list[dict[str, object]] = [
    {
        "original_text": "Large pothole on Station Road near Nanded bus stand causing delays.",
        "description": "Large pothole on Station Road near Nanded bus stand causing delays.",
        "category_id": "C001",
        "location": "Station Road, Nanded",
        "taluka": "Nanded",
        "locality": "Station Road",
        "language": "en",
        "urgency": "HIGH",
        "confidence_override": 0.96,
    },
    {
        "original_text": "Drinking water pipeline leakage near Market Ward since 3 days.",
        "description": "Drinking water pipeline leakage near Market Ward since 3 days.",
        "category_id": "C004",
        "location": "Market Ward, Bhokar",
        "taluka": "Bhokar",
        "locality": "Market Ward",
        "language": "en",
        "urgency": "HIGH",
        "confidence_override": 0.95,
    },
    {
        "original_text": "Garbage has not been collected from Shivaji Nagar lane for a week.",
        "description": "Garbage has not been collected from Shivaji Nagar lane for a week.",
        "category_id": "C006",
        "location": "Shivaji Nagar, Nanded",
        "taluka": "Nanded",
        "locality": "Shivaji Nagar",
        "language": "en",
        "urgency": "MEDIUM",
        "confidence_override": 0.93,
    },
    {
        "original_text": "माझ्या भागात रस्त्यावर मोठा खड्डा पडला आहे, कृपया त्वरित दुरुस्ती करा.",
        "description": "माझ्या भागात रस्त्यावर मोठा खड्डा पडला आहे, कृपया त्वरित दुरुस्ती करा.",
        "category_id": "C001",
        "location": "वजीराबाद, नांदेड",
        "taluka": "Nanded",
        "locality": "Wazirabad",
        "language": "mr",
        "urgency": "HIGH",
        "confidence_override": 0.94,
    },
    {
        "original_text": "हमारे वार्ड में स्ट्रीट लाइट पिछले 5 दिनों से बंद है।",
        "description": "हमारे वार्ड में स्ट्रीट लाइट पिछले 5 दिनों से बंद है।",
        "category_id": "C009",
        "location": "Main Chowk, Loha",
        "taluka": "Loha",
        "locality": "Main Chowk",
        "language": "hi",
        "urgency": "MEDIUM",
        "confidence_override": 0.92,
    },
    {
        "original_text": "Women safety harassment concern near college gate in the evening.",
        "description": "Women safety harassment concern near college gate in the evening.",
        "category_id": "C017",
        "location": "College Road, Nanded",
        "taluka": "Nanded",
        "locality": "College Road",
        "language": "en",
        "urgency": "CRITICAL",
        "confidence_override": 0.97,
    },
    {
        "original_text": "Exposed live electrical wire hanging low near primary school gate.",
        "description": "Exposed live electrical wire hanging low near primary school gate.",
        "category_id": "C010",
        "location": "School Lane, Degloor",
        "taluka": "Degloor",
        "locality": "School Lane",
        "language": "en",
        "urgency": "CRITICAL",
        "confidence_override": 0.95,
    },
    {
        "original_text": "Issue near old chowk area causing civic inconvenience, please inspect.",
        "description": "Issue near old chowk area causing civic inconvenience, please inspect.",
        "category_id": "C001",
        "location": "Old Chowk, Hadgaon",
        "taluka": "Hadgaon",
        "locality": "Old Chowk",
        "language": "en",
        "urgency": "MEDIUM",
        "confidence_override": 0.48,
    },
]


def main() -> None:
    cfg = get_settings()
    factory = get_session_factory(cfg)
    actor = ActorContext(
        user_id="demo-seed-citizen",
        role="citizen",
        auth_mode="system",
    )
    created = 0
    with factory() as db, system_rls_context(db):
        existing_texts = set(db.scalars(select(Grievance.original_text)).all())
        for case in _DEMO_CASES:
            if case["original_text"] in existing_texts:
                continue
            payload = GrievanceSubmitRequest(
                original_text=str(case["original_text"]),
                description=str(case["description"]),
                category_id=str(case["category_id"]),
                location=str(case["location"]),
                taluka=str(case["taluka"]),
                locality=str(case["locality"]),
                language=str(case["language"]),
                urgency=str(case["urgency"]),
                citizen_confirmed=True,
                citizen_id="demo-seed-citizen",
                confidence_override=case["confidence_override"],
            )
            resume_or_submit_grievance(db, payload, settings=cfg, actor=actor)
            created += 1
    print(f"SEED_DEMO_LIVE_OK created={created}")


if __name__ == "__main__":
    main()
