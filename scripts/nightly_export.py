"""Run the nightly telemetry backup and KPI pipeline."""

from __future__ import annotations

import csv
import logging
import os
import subprocess
import sys
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path

from sqlalchemy import select

REPOSITORY_ROOT = Path(__file__).resolve().parents[1]
API_ROOT = REPOSITORY_ROOT / "services" / "api"
if str(API_ROOT) not in sys.path:
    sys.path.insert(0, str(API_ROOT))
if str(REPOSITORY_ROOT) not in sys.path:
    sys.path.insert(0, str(REPOSITORY_ROOT))

from app.db.base import SessionLocal  # noqa: E402
from app.db.models import TelemetryEventRecord  # noqa: E402
from app.models.job_run import JobRun  # noqa: E402
from services.job_runner import (  # noqa: E402
    create_pending_run,
    has_completed_for_date,
    has_processing_lock,
    mark_completed,
    mark_failed,
    mark_processing,
)

JOB_NAME = "nightly_export"
CSV_FIELDS = (
    "event_id",
    "session_id",
    "event_type",
    "schema_version",
    "request_id",
    "received_at",
)
logger = logging.getLogger(JOB_NAME)
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s job=nightly_export status=%(job_status)s %(message)s",
)


def log_event(level: int, status: str, message: str, *args: object) -> None:
    logger.log(level, message, *args, extra={"job_status": status})


def resolve_target_date() -> date:
    value = os.getenv("TARGET_DATE")
    if value:
        return date.fromisoformat(value)
    return datetime.now(timezone.utc).date() - timedelta(days=1)


def export_csv(db, target_date: date) -> None:
    output_dir = REPOSITORY_ROOT / "data" / "raw"
    output_dir.mkdir(parents=True, exist_ok=True)
    output_path = output_dir / f"telemetry_{target_date.isoformat()}.csv"
    if output_path.exists():
        return

    start = datetime.combine(target_date, time.min, tzinfo=timezone.utc)
    end = start + timedelta(days=1)
    events = db.scalars(
        select(TelemetryEventRecord)
        .where(
            TelemetryEventRecord.received_at >= start,
            TelemetryEventRecord.received_at < end,
        )
        .order_by(TelemetryEventRecord.received_at, TelemetryEventRecord.event_id)
    )
    with output_path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.DictWriter(csv_file, fieldnames=CSV_FIELDS)
        writer.writeheader()
        for event in events:
            writer.writerow(
                {
                    "event_id": event.event_id,
                    "session_id": event.session_id,
                    "event_type": event.event_type,
                    "schema_version": event.schema_version,
                    "request_id": event.request_id,
                    "received_at": event.received_at.isoformat(),
                }
            )


def run() -> int:
    target_date = resolve_target_date()
    db = SessionLocal()
    run_record: JobRun | None = None
    try:
        if has_processing_lock(db, JOB_NAME):
            log_event(logging.INFO, "locked", "Cancellation due to active lock")
            return 0
        if has_completed_for_date(db, JOB_NAME, target_date):
            log_event(
                logging.INFO,
                "skipped",
                "Skipping duplicate for target_date=%s",
                target_date,
            )
            return 0

        run_record = create_pending_run(db, JOB_NAME, target_date)
        log_event(logging.INFO, "pending", "Execution created")
        mark_processing(db, run_record)
        log_event(logging.INFO, "processing", "Execution started")

        export_csv(db, target_date)
        subprocess.run(
            [
                "python",
                "-m",
                "data.pipelines.telemetry_kpi_daily.run",
                "--no-prefect",
            ],
            check=True,
            capture_output=True,
            text=True,
            cwd=REPOSITORY_ROOT,
        )
        mark_completed(db, run_record)
        log_event(logging.INFO, "completed", "Execution finished")
        return 0
    except subprocess.CalledProcessError as exc:
        error_message = f"Pipeline failed: {exc.stderr.strip() or str(exc)}"
        log_event(logging.ERROR, "failed", error_message)
        if run_record is not None and run_record.status == "processing":
            mark_failed(db, run_record, error_message)
        return 1
    except Exception as exc:
        error_message = str(exc)
        log_event(logging.ERROR, "failed", error_message)
        if run_record is not None and run_record.status == "processing":
            mark_failed(db, run_record, error_message)
        return 1
    finally:
        if run_record is not None and run_record.status == "processing":
            mark_failed(db, run_record, "Job exited before reaching a terminal state")
        db.close()


if __name__ == "__main__":
    raise SystemExit(run())
