# Business Data Insights Dashboard

> **Live Demo:** [business-data-insights-bi.netlify.app](https://business-data-insights-bi.netlify.app) · **API:** [api-production-7d11e1ca.up.railway.app](https://api-production-7d11e1ca.up.railway.app) · **Swagger Docs:** [/docs](https://api-production-7d11e1ca.up.railway.app/docs)
>
> *Runs in zero-friction Public Demo Mode (`AUTH_REQUIRED=false`, deterministic + Auto-Insights, zero API keys required) — click any demo dataset and explore immediately.*

A platform that ingests business data from uploaded files (CSV, Excel, JSON) or read-only PostgreSQL connections, lets users inspect datasets transparently, ask natural-language questions, view validated queries/plans, inspect tables and interactive charts, save/export reports, and monitor background processing jobs.

## Architecture

- **Backend**: FastAPI (`backend/app`), Pandas + NumPy for file parsing/inspection/analysis, SQLAlchemy + `psycopg` for PostgreSQL metadata & read-only query execution, `sqlparse` for AST/token-level SQL validation, Celery + Redis for background jobs (with automatic in-process fallback when Redis/Celery is disabled for local/test runs).
- **Frontend**: React + TypeScript + Vite (`frontend/`), Recharts for accessible charts, responsive keyboard-friendly UI.
- **Persistence**: Application metadata, encrypted connection credentials, question history, saved reports, and job records stored in SQLite (local default) or PostgreSQL (`APP_DATABASE_URL`).

## Security, Privacy & Retention Policy

See [DATA_RETENTION_AND_SECURITY.md](docs/DATA_RETENTION_AND_SECURITY.md) for:
- File upload size limits, filename sanitization, and storage/deletion policy
- Credential encryption (`APP_SECRET_KEY` / Fernet) and read-only PostgreSQL safeguards
- SQL validation rules, row limits, and statement timeout enforcement
- Retention windows and cleanup behavior

## Quick Start (Local Development without Docker)

### Backend
```powershell
cd backend
python -m venv .venv
.venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn app.main:app --reload --port 8000
```

### Frontend
```powershell
cd frontend
npm install
npm run dev
```

### Tests
```powershell
cd backend
pytest
```

## Quick Start (Docker Compose with PostgreSQL + Redis + Celery)

```powershell
docker compose up --build
```
- Frontend: http://localhost:5173
- Backend API & Docs: http://localhost:8000/docs
