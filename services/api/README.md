# TrackFlow inventory API

FastAPI service backed by PostgreSQL. Stock is derived from the append-only
movement ledger; schema creation and initial warehouse data are owned by
Alembic migrations.

The API exposes article lifecycle management, lots, immutable entry/output/
adjustment movements, stock queries and reorder signals. Article deletion is a
logical deactivation and never removes ledger history.

## Nightly telemetry export

Apply the `0004_job_runs` Alembic migration before running the export. The
scheduled command exports the previous UTC day's `telemetry_events` to
`data/raw/telemetry_YYYY-MM-DD.csv` and records `pending`, `processing`,
`completed`, or `failed` state in `job_runs`.

The production cron expression is **`0 2 * * *` (02:00 UTC every day)**. The
ready-to-install entry is
[`infra/cron/nightly_export.cron`](../../infra/cron/nightly_export.cron).
It invokes:

```bash
.venv/bin/python scripts/nightly_export.py
```

The operating-system crontab is used instead of APScheduler inside FastAPI to
isolate the job process, avoid duplicate executions with multiple Uvicorn
workers, and remain resilient when the API restarts.

## Local setup

```bash
python -m venv .venv
.venv/bin/pip install -r requirements.txt
export DATABASE_URL=postgresql+psycopg://trackflow:trackflow@localhost:5432/trackflow
.venv/bin/alembic upgrade head
.venv/bin/uvicorn app.main:app --reload
```

The database and `trackflow` role must exist before applying the migration.

Run the focused test suite with:

```bash
.venv/bin/pip install -r requirements-dev.txt
.venv/bin/pytest
```

Set `TEST_DATABASE_URL` to a dedicated PostgreSQL database to run concurrency,
transaction visibility and append-only ledger tests. The criterion-to-test
mapping is documented in `specs/inventory-manager/test-matrix.md`.
