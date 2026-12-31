"""Pydantic v2 schemas for categories, departments, and historical grievances."""

from __future__ import annotations

from datetime import date

from pydantic import BaseModel, ConfigDict


class DepartmentOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    department_id: str
    department_name: str
    service_scope: str
    jurisdiction_type: str
    jurisdiction_mapping: str
    contact_email_demo: str
    contact_channel: str
    mock_webhook_id: str
    is_real_contact: bool
    notes: str


class CategoryOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    category_id: str
    category: str
    subcategory: str
    responsible_department_id: str
    responsible_department: str
    default_assignee: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    default_priority: str
    auto_resolution_allowed: bool
    policy_note: str


class HistoricalGrievanceOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    grievance_id: str
    complaint_text: str
    category_id: str
    category: str
    subcategory: str
    department_id: str
    broad_location_taluka: str
    broad_location_locality: str
    submission_date: date
    resolution_date: date | None = None
    status: str
    resolution_text: str | None = None
    citizen_feedback: str
    priority: str
    sla_days: int
    sensitive: bool
    identity_hiding: bool
    resolution_actor: str
    ai_auto_closed: bool
    data_origin: str
