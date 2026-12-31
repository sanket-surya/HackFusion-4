"""Dataset validation and seeding script for HackFusion 4.0.

Supports both the exact uploaded filenames (`department_directory (1).csv`, etc.)
and standard filenames (`department_directory.csv`, etc.), validates required
columns, unique IDs, all 3 required joins, and policy invariants, then seeds
department_directory, category_master, grievance_history, and grievance_embeddings.
"""

from __future__ import annotations

import argparse
import re
import sys
from pathlib import Path
from typing import Any

import pandas as pd
from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from backend.app.config import Settings, get_settings
from backend.app.db.models import (
    CategoryMaster,
    DepartmentDirectory,
    GrievanceEmbedding,
    GrievanceHistory,
)
from backend.app.db.session import get_session_factory, init_db, system_rls_context
from backend.app.services.embeddings import compute_embedding

DATASET_CANDIDATES: dict[str, list[str]] = {
    "departments": [
        "department_directory.csv",
        "department_directory (1).csv",
        "data/department_directory.csv",
        "data/department_directory (1).csv",
    ],
    "categories": [
        "grievance_category_master.csv",
        "grievance_category_master (1).csv",
        "data/grievance_category_master.csv",
        "data/grievance_category_master (1).csv",
    ],
    "history": [
        "mock_grievance_history.csv",
        "mock_grievance_history (1).csv",
        "data/mock_grievance_history.csv",
        "data/mock_grievance_history (1).csv",
    ],
}

REQUIRED_COLUMNS: dict[str, set[str]] = {
    "departments": {
        "department_id",
        "department_name",
        "service_scope",
        "jurisdiction_type",
        "jurisdiction_mapping",
        "contact_email_demo",
        "contact_channel",
        "mock_webhook_id",
        "is_real_contact",
        "notes",
    },
    "categories": {
        "category_id",
        "category",
        "subcategory",
        "responsible_department_id",
        "responsible_department",
        "default_assignee",
        "sla_days",
        "sensitive",
        "identity_hiding",
        "default_priority",
        "auto_resolution_allowed",
        "policy_note",
    },
    "history": {
        "grievance_id",
        "complaint_text",
        "category_id",
        "category",
        "subcategory",
        "department_id",
        "broad_location_taluka",
        "broad_location_locality",
        "submission_date",
        "resolution_date",
        "status",
        "resolution_text",
        "citizen_feedback",
        "priority",
        "sla_days",
        "sensitive",
        "identity_hiding",
        "resolution_actor",
        "ai_auto_closed",
        "data_origin",
    },
}


def resolve_dataset_paths(root: Path = PROJECT_ROOT) -> dict[str, Path]:
    """Locate the three required CSVs without altering existing filenames."""
    resolved: dict[str, Path] = {}
    for key, candidates in DATASET_CANDIDATES.items():
        found = next((root / rel for rel in candidates if (root / rel).is_file()), None)
        if found is None:
            raise FileNotFoundError(
                f"Could not locate {key} dataset CSV. Checked: {', '.join(candidates)}"
            )
        resolved[key] = found
    return resolved


def _parse_bool(val: Any) -> bool:
    if isinstance(val, bool):
        return val
    return str(val).strip().lower() in {"true", "1", "yes"}


def validate_datasets(root: Path = PROJECT_ROOT) -> dict[str, Any]:
    """Load, validate columns, uniqueness, joins, and safety invariants across all 3 CSVs."""
    paths = resolve_dataset_paths(root)
    dept_df = pd.read_csv(paths["departments"], encoding="utf-8-sig")
    cat_df = pd.read_csv(paths["categories"], encoding="utf-8-sig")
    hist_df = pd.read_csv(paths["history"], encoding="utf-8-sig")

    for key, df in (("departments", dept_df), ("categories", cat_df), ("history", hist_df)):
        missing = REQUIRED_COLUMNS[key] - set(df.columns)
        if missing:
            raise ValueError(f"{key} CSV missing required columns: {sorted(missing)}")

    if not dept_df["department_id"].is_unique:
        raise ValueError("department_directory.department_id contains duplicates")
    if not cat_df["category_id"].is_unique:
        raise ValueError("grievance_category_master.category_id contains duplicates")
    if not hist_df["grievance_id"].is_unique:
        raise ValueError("mock_grievance_history.grievance_id contains duplicates")

    # Join checks required by master prompt & Dataset Usage Guide
    if not hist_df["category_id"].isin(cat_df["category_id"]).all():
        bad = set(hist_df["category_id"]) - set(cat_df["category_id"])
        raise ValueError(f"Invalid join history.category_id -> category_master: {sorted(bad)}")

    if not hist_df["department_id"].isin(dept_df["department_id"]).all():
        bad = set(hist_df["department_id"]) - set(dept_df["department_id"])
        raise ValueError(
            f"Invalid join history.department_id -> department_directory: {sorted(bad)}"
        )

    if not cat_df["responsible_department_id"].isin(dept_df["department_id"]).all():
        bad = set(cat_df["responsible_department_id"]) - set(dept_df["department_id"])
        raise ValueError(
            f"Invalid join category_master.responsible_department_id -> department: {sorted(bad)}"
        )

    # Synthetic & safety invariants
    if any(_parse_bool(v) for v in dept_df["is_real_contact"]):
        raise ValueError("department_directory must have is_real_contact=False for all entries")

    sensitive_auto_closed = hist_df[
        hist_df["sensitive"].map(_parse_bool) & hist_df["ai_auto_closed"].map(_parse_bool)
    ]
    if len(sensitive_auto_closed) > 0:
        raise ValueError(
            "Historical dataset violated invariant: sensitive record marked ai_auto_closed"
        )

    return {
        "paths": {k: str(v) for k, v in paths.items()},
        "counts": {
            "departments": len(dept_df),
            "categories": len(cat_df),
            "history": len(hist_df),
        },
        "joins_valid": True,
        "dept_df": dept_df,
        "cat_df": cat_df,
        "hist_df": hist_df,
    }


def redact_history_summary(row: dict[str, Any]) -> str:
    """Create a safe RAG display summary that hides sensitive complaint details."""
    if _parse_bool(row["sensitive"]) or _parse_bool(row["identity_hiding"]):
        return (
            f"[REDACTED SENSITIVE RECORD] Category {row['category_id']} "
            f"({row['subcategory']}) in {row['broad_location_taluka']}"
        )
    return str(row["complaint_text"])


def seed_database(
    session: Session,
    settings: Settings | None = None,
    force_reseed: bool = False,
) -> dict[str, int]:
    """Seed validated CSVs + 800 embeddings into the database idempotently."""
    cfg = settings or get_settings()
    report = validate_datasets()
    dept_df: pd.DataFrame = report["dept_df"]
    cat_df: pd.DataFrame = report["cat_df"]
    hist_df: pd.DataFrame = report["hist_df"]

    existing_depts = session.scalar(select(func.count()).select_from(DepartmentDirectory)) or 0
    existing_cats = session.scalar(select(func.count()).select_from(CategoryMaster)) or 0
    existing_hist = session.scalar(select(func.count()).select_from(GrievanceHistory)) or 0
    existing_emb = session.scalar(
        select(func.count())
        .select_from(GrievanceEmbedding)
        .where(GrievanceEmbedding.source_type == "history")
    ) or 0

    if (
        not force_reseed
        and existing_depts == len(dept_df)
        and existing_cats == len(cat_df)
        and existing_hist == len(hist_df)
        and existing_emb == len(hist_df)
    ):
        return {
            "departments": existing_depts,
            "categories": existing_cats,
            "history": existing_hist,
            "embeddings": existing_emb,
        }

    # Upsert static reference tables so live grievances & work orders keep FK integrity on --force
    dept_records = [
        DepartmentDirectory(
            department_id=str(row["department_id"]),
            department_name=str(row["department_name"]),
            service_scope=str(row["service_scope"]),
            jurisdiction_type=str(row["jurisdiction_type"]),
            jurisdiction_mapping=str(row["jurisdiction_mapping"]),
            contact_email_demo=str(row["contact_email_demo"]),
            contact_channel=str(row["contact_channel"]),
            mock_webhook_id=str(row["mock_webhook_id"]),
            is_real_contact=_parse_bool(row["is_real_contact"]),
            notes=str(row["notes"]),
        )
        for row in dept_df.to_dict(orient="records")
    ]
    for dept_rec in dept_records:
        session.merge(dept_rec)
    session.flush()

    cat_records = [
        CategoryMaster(
            category_id=str(row["category_id"]),
            category=str(row["category"]),
            subcategory=str(row["subcategory"]),
            responsible_department_id=str(row["responsible_department_id"]),
            responsible_department=str(row["responsible_department"]),
            default_assignee=str(row["default_assignee"]),
            sla_days=int(row["sla_days"]),
            sensitive=_parse_bool(row["sensitive"]),
            identity_hiding=_parse_bool(row["identity_hiding"]),
            default_priority=str(row["default_priority"]),
            auto_resolution_allowed=_parse_bool(row["auto_resolution_allowed"]),
            policy_note=str(row["policy_note"]),
        )
        for row in cat_df.to_dict(orient="records")
    ]
    for cat_rec in cat_records:
        session.merge(cat_rec)
    session.flush()

    session.execute(delete(GrievanceEmbedding).where(GrievanceEmbedding.source_type == "history"))
    session.execute(delete(GrievanceHistory))
    session.flush()

    hist_records: list[GrievanceHistory] = []
    emb_records: list[GrievanceEmbedding] = []

    for row in hist_df.to_dict(orient="records"):
        sub_date = pd.to_datetime(row["submission_date"]).date()
        res_raw = row["resolution_date"]
        has_res = pd.notna(res_raw) and bool(str(res_raw).strip())
        res_date = pd.to_datetime(res_raw).date() if has_res else None
        res_text = str(row["resolution_text"]) if pd.notna(row["resolution_text"]) else None
        is_sensitive = _parse_bool(row["sensitive"])
        is_id_hide = _parse_bool(row["identity_hiding"])
        complaint_text = str(row["complaint_text"])
        taluka = str(row["broad_location_taluka"])
        locality = str(row["broad_location_locality"])
        gid = str(row["grievance_id"])

        hist_records.append(
            GrievanceHistory(
                grievance_id=gid,
                complaint_text=complaint_text,
                category_id=str(row["category_id"]),
                category=str(row["category"]),
                subcategory=str(row["subcategory"]),
                department_id=str(row["department_id"]),
                broad_location_taluka=taluka,
                broad_location_locality=locality,
                submission_date=sub_date,
                resolution_date=res_date,
                status=str(row["status"]),
                resolution_text=res_text,
                citizen_feedback=str(row["citizen_feedback"]),
                priority=str(row["priority"]),
                sla_days=int(row["sla_days"]),
                sensitive=is_sensitive,
                identity_hiding=is_id_hide,
                resolution_actor=str(row["resolution_actor"]),
                ai_auto_closed=_parse_bool(row["ai_auto_closed"]),
                data_origin=str(row["data_origin"]),
            )
        )

        search_text = f"{complaint_text} {row['category']} {row['subcategory']} {taluka} {locality}"
        emb_records.append(
            GrievanceEmbedding(
                id=f"hist:{gid}",
                source_type="history",
                grievance_id=gid,
                category_id=str(row["category_id"]),
                taluka=taluka,
                locality=locality,
                submission_date=sub_date,
                status=str(row["status"]),
                sensitive=is_sensitive or is_id_hide,
                redacted_summary=redact_history_summary(row),
                search_text=search_text,
                embedding=compute_embedding(search_text, dim=cfg.embedding_dim),
            )
        )

    session.add_all(hist_records)
    session.flush()
    session.add_all(emb_records)
    session.commit()

    return {
        "departments": len(dept_records),
        "categories": len(cat_records),
        "history": len(hist_records),
        "embeddings": len(emb_records),
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate and seed HackFusion 4.0 datasets.")
    parser.add_argument(
        "--validate-only", action="store_true", help="Only validate CSVs and joins."
    )
    parser.add_argument("--force", action="store_true", help="Force reseed even if counts match.")
    args = parser.parse_args()

    validation = validate_datasets()
    print(f"Dataset files mapped: {validation['paths']}")
    print(f"Record counts verified: {validation['counts']}")
    print(f"Required joins valid: {validation['joins_valid']}")

    if args.validate_only:
        return 0

    settings = get_settings()
    init_db(settings)
    factory = get_session_factory(settings)
    with factory() as session, system_rls_context(session):
        counts = seed_database(session, settings=settings, force_reseed=args.force)
    safe_target = re.sub(r"://[^/@\s]+@", "://***@", str(settings.resolved_database_url))
    print(f"Seeded database ({safe_target}): {counts}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
