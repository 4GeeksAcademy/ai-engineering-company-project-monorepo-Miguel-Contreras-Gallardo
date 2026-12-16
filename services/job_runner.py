"""Database-backed state transitions for scheduled jobs."""

from datetime import date, datetime, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.job_run import JobRun


def has_processing_lock(db: Session, job_name: str) -> bool:
    """Return whether a job currently has a processing execution."""
    return db.scalar(
        select(JobRun.id)
        .where(JobRun.job_name == job_name, JobRun.status == "processing")
        .limit(1)
    ) is not None


def has_completed_for_date(db: Session, job_name: str, target_date: date) -> bool:
    """Return whether a job completed successfully for the target date."""
    return db.scalar(
        select(JobRun.id)
        .where(
            JobRun.job_name == job_name,
            JobRun.target_date == target_date,
            JobRun.status == "completed",
        )
        .limit(1)
    ) is not None


def create_pending_run(db: Session, job_name: str, target_date: date) -> JobRun:
    """Create and persist a new pending execution."""
    run = JobRun(job_name=job_name, target_date=target_date, status="pending")
    db.add(run)
    db.commit()
    db.refresh(run)
    return run


def mark_processing(db: Session, run: JobRun) -> JobRun:
    """Transition an execution to processing."""
    run.status = "processing"
    run.started_at = datetime.now(timezone.utc)
    db.commit()
    db.refresh(run)
    return run


def mark_completed(db: Session, run: JobRun) -> JobRun:
    """Transition an execution to completed."""
    run.status = "completed"
    run.finished_at = datetime.now(timezone.utc)
    run.error_message = None
    db.commit()
    db.refresh(run)
    return run


def mark_failed(db: Session, run: JobRun, error_message: str) -> JobRun:
    """Transition an execution to failed and retain a bounded error message."""
    run.status = "failed"
    run.finished_at = datetime.now(timezone.utc)
    run.error_message = error_message[:4000]
    db.commit()
    db.refresh(run)
    return run
