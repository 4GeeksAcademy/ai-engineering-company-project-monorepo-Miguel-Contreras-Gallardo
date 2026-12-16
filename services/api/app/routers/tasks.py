"""Task status endpoint backed by Celery's result backend."""

from typing import Any

from celery.result import AsyncResult
from fastapi import APIRouter
from pydantic import BaseModel

from services.celery_app import celery_app


class TaskStatusResponse(BaseModel):
    task_id: str
    status: str
    result: Any


router = APIRouter(prefix="/tasks", tags=["tasks"])


@router.get("/{task_id}", response_model=TaskStatusResponse)
def get_task_status(task_id: str) -> TaskStatusResponse:
    """Return a normalized status and result for a Celery task."""
    task = AsyncResult(task_id, app=celery_app)
    status = task.status.lower()
    if status == "retry":
        status = "pending"
    if status not in {"pending", "started", "success", "failure"}:
        status = "pending"

    result: Any = None
    if status == "success":
        result = task.result
    elif status == "failure":
        result = str(task.result)

    return TaskStatusResponse(task_id=task_id, status=status, result=result)
