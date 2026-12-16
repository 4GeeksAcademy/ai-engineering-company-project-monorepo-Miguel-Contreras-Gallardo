"""Celery tasks for operations that should not block API workers."""

from __future__ import annotations

import json
import logging
import time
from datetime import datetime

from app.db.base import SessionLocal
from app.models.dead_letter_task import DeadLetterTask

from services.celery_app import celery_app

logger = logging.getLogger(__name__)


def _log_task(
    level: int,
    *,
    task_id: str,
    attempt: int,
    status: str,
    duration_ms: float,
    message: str,
) -> None:
    logger.log(
        level,
        "task_id=%s attempt=%d status=%s duration_ms=%.2f %s",
        task_id,
        attempt,
        status,
        duration_ms,
        message,
    )


def _record_dead_letter(
    *,
    task_id: str,
    attempt: int,
    error_message: str,
    payload: dict[str, str],
) -> None:
    with SessionLocal() as db:
        db.add(
            DeadLetterTask(
                task_id=task_id,
                task_name="services.celery_tasks.generate_telemetry_report",
                attempt=attempt,
                error_message=error_message,
                payload=json.dumps(payload, separators=(",", ":")),
            )
        )
        db.commit()


@celery_app.task(
    bind=True,
    max_retries=3,
    name="services.celery_tasks.generate_telemetry_report",
)
def generate_telemetry_report(
    self,
    start_date: str,
    end_date: str,
) -> dict:
    """Build the telemetry report from lightweight ISO date references."""
    task_id = str(self.request.id)
    attempt = self.request.retries + 1
    started = time.perf_counter()
    _log_task(
        logging.INFO,
        task_id=task_id,
        attempt=attempt,
        status="started",
        duration_ms=0,
        message="telemetry report task started",
    )

    try:
        from app.routers.telemetry_reports import _build_metrics_report

        result = _build_metrics_report(
            datetime.fromisoformat(start_date),
            datetime.fromisoformat(end_date),
        )
    except Exception as exc:
        duration_ms = (time.perf_counter() - started) * 1000
        detail = getattr(exc, "detail", str(exc))
        error_message = f"{type(exc).__name__}: {detail}"
        serializable_error = RuntimeError(error_message)
        if self.request.retries >= self.max_retries:
            _log_task(
                logging.ERROR,
                task_id=task_id,
                attempt=attempt,
                status="failure",
                duration_ms=duration_ms,
                message=error_message,
            )
            payload = {"start_date": start_date, "end_date": end_date}
            _record_dead_letter(
                task_id=task_id,
                attempt=attempt,
                error_message=error_message,
                payload=payload,
            )
            generate_telemetry_report.apply_async(
                args=[start_date, end_date],
                queue="dlq",
                task_id=task_id,
            )
            _log_task(
                logging.ERROR,
                task_id=task_id,
                attempt=attempt,
                status="dlq",
                duration_ms=duration_ms,
                message=error_message,
            )
            raise serializable_error from exc

        countdown = 2 ** self.request.retries
        _log_task(
            logging.WARNING,
            task_id=task_id,
            attempt=attempt,
            status="retry",
            duration_ms=duration_ms,
            message=f"{error_message}; countdown={countdown}s",
        )
        raise self.retry(exc=serializable_error, countdown=countdown)

    duration_ms = (time.perf_counter() - started) * 1000
    _log_task(
        logging.INFO,
        task_id=task_id,
        attempt=attempt,
        status="success",
        duration_ms=duration_ms,
        message="telemetry report task completed",
    )
    return result
