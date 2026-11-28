# Dataset Usage & Schema Mapping

All datasets in this project are **100% synthetic hackathon demonstration data** (`data_origin=SYNTHETIC_DEMO`).

## Supplied File Mapping

`scripts/seed_datasets.py` automatically detects both standard filenames and the uploaded ` (1)` suffixed filenames without altering source files:

| Logical Dataset | Uploaded Filename in Repo | Target Table | Row Count |
| --- | --- | --- | --- |
| Department Directory | `department_directory (1).csv` | `department_directory` | 20 |
| Category Master | `grievance_category_master (1).csv` | `category_master` | 30 |
| Synthetic Grievance History | `mock_grievance_history (1).csv` | `grievance_history` + `grievance_embeddings` | 800 |
| Dataset Notes | `README_dataset_notes.txt` | Reference notes | — |
| Dataset Guide | `HackFusion_Dataset_Guide (1).pdf` | Reference specification | — |

## Validated Foreign-Key Joins

Before seeding or application startup, `validate_datasets()` enforces:

1. `mock_grievance_history.category_id -> grievance_category_master.category_id`
2. `mock_grievance_history.department_id -> department_directory.department_id`
3. `grievance_category_master.responsible_department_id -> department_directory.department_id`

## Safety Invariants Checked on Seed

- All `department_directory` rows have `is_real_contact = False`, `.invalid` synthetic emails, and mock webhook IDs (`MOCK-WEBHOOK-D00X`).
- `0` sensitive rows in `mock_grievance_history` have `ai_auto_closed = True`.
- Sensitive historical entries (`C010`, `C017`, `C018`, `C026`, `C030`) are masked with `[REDACTED SENSITIVE RECORD]` inside `grievance_embeddings.redacted_summary` and `GET /api/grievances/history`.
- All source IDs (`D001`–`D020`, `C001`–`C030`, `GRV-00001`–`GRV-00800`) are preserved unmodified.
