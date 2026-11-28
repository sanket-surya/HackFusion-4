# Demo Script — HackFusion 4.0

Execute automatically with:

```powershell
.\.venv\Scripts\python.exe scripts\run_demos.py
```

Latest verified run output is saved to `backend/local_data/demo_runs_report.json`.

## Scenario A — Routine Case (`C001` Road Pothole)

- **Input**: `"There is a pothole near Pathrad. Two-wheelers are having difficulty passing."`
- **Step 1 (Intake Draft)**: Extracts `C001` -> `D001`, `confidence = 0.95` (`HIGH`), `confirmation_required = true`.
- **Step 2 (Citizen Confirm & Submit)**:
  - `policy_decision`: `ROUTINE_ELIGIBLE`
  - RAG evidence retrieved: includes historical `GRV-00036` (Pathrad pothole) marked `"Supporting evidence only. Not a final decision."`
  - SLA: `sla_days = 5`, `sla_risk = ON_TRACK`
  - Controlled action: creates simulated work order (`WO-SIM-...`, `is_simulated = true`)
  - Audit & Trace: 5 audit events and 12 trace spans recorded (`trace-c9481cfba2a7461d` in latest verification run).

## Scenario B — Sensitive Case (`C017` Women Safety)

- **Input**: `"I want to confidentially report a women-safety concern."`
- **Step 1 (Intake Draft)**: Extracts `C017` (`sensitive=true`, `identity_hiding=true`, `auto_resolution_allowed=false` read from DB).
- **Step 2 (Citizen Confirm & Submit)**:
  - `policy_decision`: `HUMAN_REVIEW_REQUIRED`
  - `status`: `HUMAN_REVIEW_REQUIRED`, `work_order_created = false`
  - Public tracker (`X-Demo-Role: citizen`) masks `original_text` and `location` (`redacted_for_viewer = true`), while `/officer` console displays full case inside review queue.
  - Audit & Trace: 3 audit events and 9 trace spans recorded (`trace-252c85a6b8384a4e` in latest verification run).

## Scenario C — Duplicate / SLA-Risk Case (`C008` Jamb Drainage Repeat)

- **Input 1**: `"The drainage problem near Jamb has happened again."`
  - Extracts `C008`, `sla_days = 2`, `sla_risk = AT_RISK`
  - Links historical Jamb drainage cases (`GRV-00025` / `GRV-00294`), `duplicate_score = 0.8023` (`POSSIBLE_RELATED`)
- **Input 2** (near-identical repeat submission):
  - `duplicate_score = 0.9936` (`PROBABLE_DUPLICATE`), `policy_decision = DUPLICATE_ALERT_HUMAN_REVIEW`, `work_order_created = false`
  - **Preservation check**: First and second grievance IDs remain distinct (`both_ids_preserved = true`); no silent merge occurs.
