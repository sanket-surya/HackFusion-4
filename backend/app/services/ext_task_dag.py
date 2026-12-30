"""Extension 03: Multi-department Task DAGs, DFS cycle detection, and hand-off loop detection."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, datetime
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.orm import Session

from backend.app.db.models import (
    DepartmentDirectory,
    Grievance,
    GrievanceAssignment,
    GrievanceTask,
    TaskDependency,
)
from backend.app.security.auth import ActorContext
from backend.app.services.audit import append_audit_event


def _has_cycle(edges: dict[str, list[str]], start_node: str, target_node: str) -> bool:
    """Return True if adding edge (start_node -> target_node) creates a cycle."""
    if start_node == target_node:
        return True
    visited: set[str] = set()
    stack = [target_node]
    while stack:
        node = stack.pop()
        if node == start_node:
            return True
        if node in visited:
            continue
        visited.add(node)
        stack.extend(edges.get(node, []))
    return False


def detect_department_handoff_loop(db: Session, grievance_id: str) -> dict[str, Any]:
    """Detect repeated ping-pong department hand-offs (A -> B -> A) in assignment history."""
    rows = db.scalars(
        select(GrievanceAssignment)
        .where(
            GrievanceAssignment.grievance_id == grievance_id,
            GrievanceAssignment.assignment_role == "PRIMARY",
        )
        .order_by(GrievanceAssignment.created_at.asc())
    ).all()
    seq = [r.department_id for r in rows]
    seen: set[str] = set()
    loop_dept: str | None = None
    prev: str | None = None
    for dept in seq:
        if dept in seen and dept != prev:
            loop_dept = dept
            break
        seen.add(dept)
        prev = dept
    return {
        "loop_detected": loop_dept is not None,
        "loop_department_id": loop_dept,
        "sequence": seq,
    }


def create_task(
    db: Session,
    *,
    grievance_id: str,
    title: str,
    department_id: str,
    actor: ActorContext,
    assigned_to: str | None = None,
    notes: str = "",
) -> GrievanceTask:
    grv = db.get(Grievance, grievance_id)
    if grv is None:
        raise LookupError(f"Grievance '{grievance_id}' not found.")
    did = department_id.strip().upper()
    dept = db.get(DepartmentDirectory, did)
    if dept is None or not dept.is_active:
        raise ValueError(f"Department '{did}' does not exist or is inactive.")
    task = GrievanceTask(
        task_id=f"TSK-{uuid4().hex[:10].upper()}",
        grievance_id=grievance_id,
        title=title.strip()[:200],
        department_id=did,
        status="READY",
        assigned_to=(assigned_to or "").strip() or None,
        notes=notes.strip(),
    )
    db.add(task)
    append_audit_event(
        db,
        grievance=grv,
        grievance_id=grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action="DAG_TASK_CREATED",
        output_summary=f"Created task {task.task_id} ({task.title}) for {did}.",
        tool_name="create_task",
    )
    db.commit()
    db.refresh(task)
    return task


def add_dependency(
    db: Session,
    *,
    grievance_id: str,
    task_id: str,
    depends_on_task_id: str,
    actor: ActorContext,
) -> TaskDependency:
    task = db.get(GrievanceTask, task_id)
    dep = db.get(GrievanceTask, depends_on_task_id)
    if task is None or dep is None:
        raise LookupError("Both task_id and depends_on_task_id must exist.")
    if task.grievance_id != grievance_id or dep.grievance_id != grievance_id:
        raise ValueError("Dependencies must link tasks belonging to the same grievance.")

    existing_deps = db.scalars(
        select(TaskDependency).where(TaskDependency.grievance_id == grievance_id)
    ).all()
    adj: dict[str, list[str]] = defaultdict(list)
    for e in existing_deps:
        adj[e.task_id].append(e.depends_on_task_id)

    if _has_cycle(adj, task_id, depends_on_task_id):
        raise ValueError(
            f"Circular dependency detected: {task_id} -> {depends_on_task_id} creates a cycle."
        )

    dup = db.scalars(
        select(TaskDependency).where(
            TaskDependency.task_id == task_id,
            TaskDependency.depends_on_task_id == depends_on_task_id,
        )
    ).first()
    if dup is not None:
        return dup

    edge = TaskDependency(
        id=f"DEP-{uuid4().hex[:10].upper()}",
        grievance_id=grievance_id,
        task_id=task_id,
        depends_on_task_id=depends_on_task_id,
    )
    db.add(edge)
    if dep.status != "COMPLETED" and task.status != "COMPLETED":
        task.status = "BLOCKED"
    append_audit_event(
        db,
        grievance_id=grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action="DAG_DEPENDENCY_ADDED",
        output_summary=f"Task {task_id} now depends on {depends_on_task_id}.",
        tool_name="add_task_dependency",
    )
    db.commit()
    db.refresh(edge)
    return edge


def complete_task(
    db: Session,
    *,
    task_id: str,
    actor: ActorContext,
    notes: str = "",
) -> dict[str, Any]:
    task = db.get(GrievanceTask, task_id)
    if task is None:
        raise LookupError(f"Task '{task_id}' not found.")
    if task.status == "COMPLETED":
        return get_grievance_dag(db, task.grievance_id)

    # Check all upstream dependencies are COMPLETED
    deps = db.scalars(
        select(TaskDependency).where(TaskDependency.task_id == task_id)
    ).all()
    for edge in deps:
        upstream = db.get(GrievanceTask, edge.depends_on_task_id)
        if upstream is not None and upstream.status != "COMPLETED":
            raise ValueError(
                f"Task {task_id} is blocked by incomplete task {upstream.task_id}."
            )

    task.status = "COMPLETED"
    task.completed_at = datetime.now(UTC)
    if notes.strip():
        task.notes = (task.notes + "\n" + notes.strip()).strip()
    db.flush()

    # Unblock downstream tasks whose prerequisites are all COMPLETED
    all_edges = db.scalars(
        select(TaskDependency).where(TaskDependency.grievance_id == task.grievance_id)
    ).all()
    downstream_ids = {e.task_id for e in all_edges if e.depends_on_task_id == task_id}
    for d_id in downstream_ids:
        d_task = db.get(GrievanceTask, d_id)
        if d_task is None or d_task.status == "COMPLETED":
            continue
        prereqs = [e.depends_on_task_id for e in all_edges if e.task_id == d_id]
        if all(
            (up := db.get(GrievanceTask, p)) is not None and up.status == "COMPLETED"
            for p in prereqs
        ):
            d_task.status = "READY"

    append_audit_event(
        db,
        grievance_id=task.grievance_id,
        actor_type="OFFICER",
        actor_name=actor.user_id,
        action="DAG_TASK_COMPLETED",
        output_summary=f"Task {task_id} ({task.department_id}) marked COMPLETED.",
        tool_name="complete_task",
    )
    db.commit()
    return get_grievance_dag(db, task.grievance_id)


def get_grievance_dag(db: Session, grievance_id: str) -> dict[str, Any]:
    tasks = list(
        db.scalars(
            select(GrievanceTask)
            .where(GrievanceTask.grievance_id == grievance_id)
            .order_by(GrievanceTask.created_at.asc())
        ).all()
    )
    edges = list(
        db.scalars(
            select(TaskDependency).where(TaskDependency.grievance_id == grievance_id)
        ).all()
    )
    total = len(tasks)
    done = sum(1 for t in tasks if t.status == "COMPLETED")
    return {
        "grievance_id": grievance_id,
        "total_tasks": total,
        "completed_tasks": done,
        "progress_pct": round((done / total) * 100.0, 1) if total else 0.0,
        "handoff_loop": detect_department_handoff_loop(db, grievance_id),
        "tasks": [
            {
                "task_id": t.task_id,
                "title": t.title,
                "department_id": t.department_id,
                "status": t.status,
                "assigned_to": t.assigned_to,
                "notes": t.notes,
                "completed_at": t.completed_at,
                "depends_on": [e.depends_on_task_id for e in edges if e.task_id == t.task_id],
            }
            for t in tasks
        ],
        "edges": [
            {"id": e.id, "task_id": e.task_id, "depends_on_task_id": e.depends_on_task_id}
            for e in edges
        ],
    }
