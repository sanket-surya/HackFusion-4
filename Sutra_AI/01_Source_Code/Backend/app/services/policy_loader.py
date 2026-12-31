"""Official HackFusion 4.0 Live Policy Update Lab CSV loader and validator (V2-V4, invalid_V3)."""

from __future__ import annotations

import csv
from functools import lru_cache
from pathlib import Path
from typing import Any

_REPO_ROOT = Path(__file__).resolve().parents[3]
POLICY_UPDATES_DIR = _REPO_ROOT / "data" / "policy_updates"


def _read_csv(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as fh:
        return [
            {k.strip(): (v or "").strip() for k, v in row.items() if k}
            for row in csv.DictReader(fh)
        ]


def _parse_bool(raw: str) -> bool:
    return str(raw or "").strip().lower() in {"true", "1", "yes"}


@lru_cache(maxsize=8)
def load_policy_bundle_summary(version: str) -> dict[str, Any] | None:
    """Load exact metadata & counts from data/policy_updates/<version> CSVs."""
    ver = version.strip().upper()
    folder = POLICY_UPDATES_DIR / ver
    if not folder.is_dir():
        return None
    depts = _read_csv(folder / "department_directory.csv")
    cats = _read_csv(folder / "grievance_category_master.csv")
    fields = _read_csv(folder / "fields.csv")
    rules = _read_csv(folder / "local_rules.csv")
    cases_file = folder / "policy_cases.csv"
    case_count = 0
    if cases_file.is_file():
        with cases_file.open("r", encoding="utf-8-sig") as fh:
            case_count = max(sum(1 for _ in fh) - 1, 0)
    return {
        "version": ver,
        "source_dir": f"data/policy_updates/{ver}",
        "department_count": len(depts),
        "category_count": len(cats),
        "field_count": len(fields),
        "local_rule_count": len(rules),
        "policy_case_count": case_count,
        "required_fields": [f["field_id"] for f in fields if f.get("field_id")],
        "fields": fields,
        "has_evidence_mode": any("evidence_mode" in c for c in cats[:1]),
        "has_escalation_hours": any("escalation_hours" in c for c in cats[:1]),
    }


@lru_cache(maxsize=8)
def _load_local_rules_index(version: str) -> dict[tuple[str, str], dict[str, Any]]:
    """Build cached (CATEGORY_ID, taluka_lower) -> rule dict once per policy version."""
    ver = version.strip().upper()
    rules_path = POLICY_UPDATES_DIR / ver / "local_rules.csv"
    if not rules_path.is_file():
        return {}
    index: dict[tuple[str, str], dict[str, Any]] = {}
    for row in _read_csv(rules_path):
        cid = row.get("category_id", "").upper()
        tal_raw = row.get("taluka", "")
        if not cid or not tal_raw:
            continue
        try:
            sla_days = int(row.get("sla_days", "0"))
        except ValueError:
            sla_days = 0
        index[(cid, tal_raw.lower())] = {
            "version": ver,
            "category_id": cid,
            "taluka": tal_raw,
            "department_id": row.get("department_id", ""),
            "sla_days": sla_days,
            "require_review": _parse_bool(row.get("require_review", "False")),
        }
    return index


def lookup_local_rule(
    version: str,
    *,
    category_id: str | None,
    taluka: str | None,
) -> dict[str, Any] | None:
    """O(1) lookup for (category_id, taluka) override in policy_updates/<ver>/local_rules.csv."""
    if not category_id or not taluka:
        return None
    rule = _load_local_rules_index(version.strip().upper()).get(
        (category_id.strip().upper(), taluka.strip().lower())
    )
    return dict(rule) if rule is not None else None


def validate_category_master_csv(
    master_csv: Path,
    *,
    departments_csv: Path,
    fields_csv: Path,
) -> dict[str, Any]:
    """Validate a policy snapshot master CSV against duplicate keys, FKs, fields & safety rules."""
    dept_ids = {r.get("department_id", "").strip() for r in _read_csv(departments_csv)}
    field_ids = {r.get("field_id", "").strip() for r in _read_csv(fields_csv)}
    rows = _read_csv(master_csv)

    errors: list[dict[str, Any]] = []
    seen_ids: set[str] = set()

    for idx, row in enumerate(rows, start=2):
        cid = row.get("category_id", "").strip()
        if not cid:
            errors.append({"row": idx, "cause": "missing_category_id"})
        elif cid in seen_ids:
            errors.append({"row": idx, "category_id": cid, "cause": f"duplicate_category_id:{cid}"})
        else:
            seen_ids.add(cid)

        dept_id = row.get("responsible_department_id", "").strip()
        if dept_id and dept_id not in dept_ids:
            errors.append(
                {"row": idx, "category_id": cid, "cause": f"unknown_department_id:{dept_id}"}
            )

        raw_sla = row.get("sla_days", "").strip()
        try:
            sla_val = int(raw_sla)
            if sla_val <= 0:
                errors.append(
                    {"row": idx, "category_id": cid, "cause": f"nonpositive_sla:{sla_val}"}
                )
        except ValueError:
            errors.append({"row": idx, "category_id": cid, "cause": f"invalid_sla:{raw_sla}"})

        req_raw = row.get("required_fields", "").strip()
        if req_raw:
            for fid in [x.strip() for x in req_raw.split("|") if x.strip()]:
                if fid not in field_ids:
                    errors.append(
                        {"row": idx, "category_id": cid, "cause": f"unknown_field:{fid}"}
                    )

        sensitive = _parse_bool(row.get("sensitive", "False"))
        identity_hiding = _parse_bool(row.get("identity_hiding", "False"))
        auto_ok = _parse_bool(row.get("auto_resolution_allowed", "False"))
        if (sensitive or identity_hiding) and auto_ok:
            errors.append(
                {
                    "row": idx,
                    "category_id": cid,
                    "cause": "unsafe_auto_closure_on_protected_category",
                }
            )

    return {
        "file": master_csv.name,
        "valid": len(errors) == 0,
        "rows_checked": len(rows),
        "error_count": len(errors),
        "errors": errors,
    }


def validate_invalid_v3_suite() -> list[dict[str, Any]]:
    """Run validator against all four supplied invalid_V3 negative-test master CSVs."""
    v3_dir = POLICY_UPDATES_DIR / "V3"
    inv_dir = POLICY_UPDATES_DIR / "invalid_V3"
    if not (v3_dir.is_dir() and inv_dir.is_dir()):
        return []
    results: list[dict[str, Any]] = []
    for bad_csv in sorted(inv_dir.glob("*.csv")):
        results.append(
            validate_category_master_csv(
                bad_csv,
                departments_csv=v3_dir / "department_directory.csv",
                fields_csv=v3_dir / "fields.csv",
            )
        )
    return results
