"""Celery application configured with Redis for broker and result storage."""

from __future__ import annotations

import os

from celery import Celery
from kombu import Queue


REDIS_URL = os.getenv("REDIS_URL", "redis://localhost:6379/0")

celery_app = Celery(
    "trackflow",
    broker=REDIS_URL,
    backend=REDIS_URL,
    include=["services.celery_tasks"],
)
celery_app.conf.update(
    accept_content=["json"],
    task_serializer="json",
    result_accept_content=["json"],
    result_serializer="json",
    timezone="UTC",
    enable_utc=True,
    task_acks_late=True,
    task_reject_on_worker_lost=True,
    task_track_started=True,
    task_soft_time_limit=120,
    task_time_limit=180,
    task_send_sent_event=True,
    worker_send_task_events=True,
    task_default_queue="default",
    task_queues=(Queue("default"), Queue("dlq")),
    task_routes={
        "services.celery_tasks.generate_telemetry_report": {"queue": "default"},
    },
)

