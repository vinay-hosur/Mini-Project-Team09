import datetime
import json

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from controller.auth import get_current_user
from controller.database import get_db
from controller.task_manager import RESULT_RETENTION, TaskManager
from models.task import TaskExecutionModel, TaskLogModel, UserModel
from tasks.storage import RESULTS_DIR, UPLOADS_DIR, resolve_artifact


router = APIRouter()


@router.get("/tasks")
@router.get("/api/tasks")
def list_tasks(db: Session = Depends(get_db), current_user: UserModel = Depends(get_current_user)):
    """Retrieves the authenticated user's tasks and execution metrics."""
    tasks = TaskManager.get_all_tasks(db, user_id=current_user.id)
    executions = db.query(TaskExecutionModel).filter(
        TaskExecutionModel.task_id.in_([task.task_id for task in tasks])
    ).order_by(TaskExecutionModel.id.asc()).all() if tasks else []
    latest = {execution.task_id: execution for execution in executions}
    result = []
    for task in tasks:
        data = task.to_dict()
        execution = latest.get(task.task_id)
        if execution:
            try:
                data["gantt_intervals"] = json.loads(execution.gantt_intervals or "[]")
            except json.JSONDecodeError:
                data["gantt_intervals"] = []
            data["execution_attempts"] = sum(item.task_id == task.task_id for item in executions)
        result.append(data)
    return result

@router.get("/tasks/{task_id}")
@router.get("/api/tasks/{task_id}")
def get_task_details(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Retrieves a task belonging to the authenticated user."""
    task = TaskManager.get_task(db, task_id, user_id=current_user.id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")
    data = task.to_dict()
    execution = db.query(TaskExecutionModel).filter(
        TaskExecutionModel.task_id == task_id,
    ).order_by(TaskExecutionModel.id.desc()).first()
    if execution:
        data["execution"] = {
            "status": execution.status,
            "started_at": execution.started_at.isoformat() if execution.started_at else None,
            "finished_at": execution.finished_at.isoformat() if execution.finished_at else None,
            "duration": execution.duration,
            "error_message": execution.error_message,
        }
        try:
            data["gantt_intervals"] = json.loads(execution.gantt_intervals or "[]")
        except json.JSONDecodeError:
            data["gantt_intervals"] = []
    data["state_history"] = [
        {"status": item.status, "message": item.message, "created_at": item.created_at.isoformat()}
        for item in db.query(TaskLogModel).filter(TaskLogModel.task_id == task_id).order_by(TaskLogModel.id.asc()).all()
    ]
    return data


@router.delete("/tasks/{task_id}")
@router.delete("/api/tasks/{task_id}")
def delete_task(
    task_id: str,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Deletes the authenticated user's workload and its stored artifacts."""
    task = TaskManager.delete_task(db, task_id, user_id=current_user.id)
    if not task:
        raise HTTPException(status_code=404, detail="Task not found")

    in_flight = task["status"] in {"SUBMITTED", "QUEUED", "READY", "RUNNING", "PAUSED"}
    cleanup_warnings = []
    if not in_flight:
        for path in (task.get("input_file"), task.get("output_file")):
            warning = TaskManager.cleanup_artifact(path)
            if warning:
                cleanup_warnings.append(warning)

    return {
        "deleted": True,
        "cleanup_deferred": in_flight,
        "cleanup_warnings": cleanup_warnings,
    }


@router.get("/tasks/{task_id}/artifact/{artifact_type}")
@router.get("/api/tasks/{task_id}/artifact/{artifact_type}")
def get_task_artifact(
    task_id: str,
    artifact_type: str,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    if artifact_type not in {"input", "output"}:
        raise HTTPException(status_code=404, detail="Artifact not found")

    task = TaskManager.get_task(db, task_id, user_id=current_user.id)
    if not task:
        raise HTTPException(status_code=404, detail="Artifact not found")

    if artifact_type == "output" and task.status == "COMPLETED":
        if task.output_expires_at is None:
            finished_at = task.completion_time or task.submission_time or datetime.datetime.utcnow()
            task.output_expires_at = finished_at + RESULT_RETENTION
            db.commit()
        if task.output_expires_at <= datetime.datetime.utcnow():
            TaskManager.cleanup_expired_results(db)
            raise HTTPException(status_code=410, detail="This result expired after the 7-day retention period.")

    artifact_path = getattr(task, f"{artifact_type}_file")
    if not artifact_path:
        raise HTTPException(status_code=404, detail="Artifact not found")

    allowed_root = UPLOADS_DIR if artifact_type == "input" else RESULTS_DIR
    resolved_path = resolve_artifact(artifact_path, allowed_root)
    if resolved_path is None or not resolved_path.is_file():
        raise HTTPException(status_code=404, detail="Artifact not found")

    return FileResponse(resolved_path, filename=resolved_path.name)
