# Sutra AI — Installation & Run Guide

## Option 1: Docker Compose (Recommended)
1. Install **Docker Desktop** (Windows 11 / macOS / Linux).
2. Inside `01_Source_Code/Other_Files` (or the repository root), copy `.env.example` to `.env` and fill in your secrets (see `Environment_Configuration.md`).
3. Start PostgreSQL (`pgvector`) + Sutra AI backend & built React frontend:
   ```bash
   docker compose up --build -d
   ```
4. Verify health:
   ```bash
   curl http://127.0.0.1:8000/api/health
   ```
5. Create the initial Admin user:
   ```bash
   docker compose exec app python scripts/create_admin.py --email admin@sutra.local --name "District Admin"
   ```
6. Open **`http://127.0.0.1:8000/login`** in your browser.

> On Windows 11, you can also double-click **`run.bat`** from the project root.

---

## Option 2: Local Development (Python 3.12 + Node 22)
### Backend
```bash
python -m venv .venv
# Windows: .venv\Scripts\activate  |  Linux/macOS: source .venv/bin/activate
pip install -r backend/requirements.txt
cp .env.example .env
uvicorn backend.app.main:app --host 0.0.0.0 --port 8000 --workers 1
```
*(If `DATABASE_URL` is blank, Sutra AI automatically runs offline using SQLite.)*

### Frontend
```bash
cd frontend
npm ci
npm run build   # production bundle served by FastAPI
# or for dev server:
npm run dev     # http://localhost:5173 (proxies /api to :8000)
```

---

## Running Tests
```bash
# Backend tests
pytest backend/tests -v

# Frontend unit tests
node --test frontend/tests/data.test.js

# ML evaluation & hyperparameter tuning (CPU-only, ~30 MB RAM)
python scripts/run_phase8_ml_eval.py
python scripts/train_and_tune_ml.py
```
