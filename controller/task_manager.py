from sqlalchemy.orm import Session
from models.task import TaskModel, TaskExecutionModel, TaskLogModel, AllocationModel
import datetime
import logging
import os
from pathlib import Path
from typing import Optional, Dict, Any, List

logger = logging.getLogger(__name__)
RESULT_RETENTION = datetime.timedelta(days=7)

class TaskManager:
    @staticmethod
    def create_task(
        db: Session,
        task_id: str,
        task_type: str,
        algorithm: str,
        input_file: Optional[str] = None,
        user_id: Optional[int] = None,
        local_policy: str = "FCFS",
        time_quantum: float = 2.0,
        required_cpu_cores: float = 0.0,
        required_ram_mb: int = 0,
        estimated_execution_time: float = 0.0,
        input_size_bytes: int = 0,
        commit: bool = True,
    ) -> TaskModel:
        task = TaskModel(
            task_id=task_id,
            task_type=task_type,
            algorithm=algorithm,
            local_policy=local_policy,
            time_quantum=time_quantum,
            required_cpu_cores=required_cpu_cores,
            required_ram_mb=required_ram_mb,
            estimated_execution_time=estimated_execution_time,
            input_size_bytes=input_size_bytes,
            status="SUBMITTED",
            input_file=input_file,
            user_id=str(user_id) if user_id is not None else None,
            submission_time=datetime.datetime.utcnow()
        )
        db.add(task)
        db.add(TaskLogModel(task_id=task_id, status="SUBMITTED", message="Workload accepted by E4."))
        if commit:
            db.commit()
            db.refresh(task)
        else:
            db.flush()
        return task

    @staticmethod
    def update_status(db: Session, task_id: str, status: str, extra_fields: Optional[Dict[str, Any]] = None) -> Optional[TaskModel]:
        task = db.query(TaskModel).filter(TaskModel.task_id == task_id).first()
        if task:
            fields = extra_fields or {}
            terminal = {"COMPLETED", "FAILED", "DISPATCH_FAILED"}
            if task.status in terminal and task.status != status:
                return task
            try:
                if extra_fields:
                    for key, value in fields.items():
                        if hasattr(task, key):
                            setattr(task, key, value)
                changed = task.status != status
                task.status = status
                if changed:
                    message = fields.get("error_message") or fields.get("message")
                    db.add(TaskLogModel(task_id=task_id, status=status, message=message))
                if status == "RUNNING":
                    execution = db.query(TaskExecutionModel).filter(
                        TaskExecutionModel.task_id == task_id,
                        TaskExecutionModel.finished_at.is_(None),
                    ).order_by(TaskExecutionModel.id.desc()).first()
                    if execution:
                        execution.status = "RUNNING"
                        execution.started_at = execution.started_at or fields.get("start_time", datetime.datetime.utcnow())
                    else:
                        db.add(TaskExecutionModel(
                            task_id=task_id,
                            status="RUNNING",
                            started_at=fields.get("start_time", datetime.datetime.utcnow()),
                        ))
                if status in terminal:
                    execution = db.query(TaskExecutionModel).filter(
                        TaskExecutionModel.task_id == task_id,
                        TaskExecutionModel.finished_at.is_(None),
                    ).order_by(TaskExecutionModel.id.desc()).first()
                    if execution:
                        execution.status = status
                        execution.finished_at = fields.get("completion_time", datetime.datetime.utcnow())
                        execution.duration = fields.get("execution_time", task.execution_time or 0.0)
                        execution.output_file = fields.get("output_file", task.output_file)
                        execution.error_message = fields.get("error_message")
                        execution.avg_cpu = fields.get("avg_cpu", task.avg_cpu or 0.0)
                        execution.peak_cpu = fields.get("peak_cpu", task.peak_cpu or 0.0)
                        execution.avg_ram = fields.get("avg_ram", task.avg_ram or 0.0)
                        execution.peak_ram = fields.get("peak_ram", task.peak_ram or 0.0)
                        if fields.get("gantt_intervals") is not None:
                            execution.gantt_intervals = fields["gantt_intervals"]
                if status == "COMPLETED" and fields.get("output_file") and not task.output_expires_at:
                    completed_at = fields.get("completion_time") or datetime.datetime.utcnow()
                    task.output_expires_at = completed_at + RESULT_RETENTION
                db.commit()
                db.refresh(task)
            except Exception:
                db.rollback()
                raise
        return task

    @staticmethod
    def begin_execution(db: Session, task_id: str) -> None:
        db.add(TaskExecutionModel(task_id=task_id, status="DISPATCHING"))
        db.commit()

    @staticmethod
    def get_task(db: Session, task_id: str, user_id: Optional[int] = None) -> Optional[TaskModel]:
        query = db.query(TaskModel).filter(TaskModel.task_id == task_id)
        if user_id is not None:
            query = query.filter(TaskModel.user_id == str(user_id))
        return query.first()

    @staticmethod
    def get_all_tasks(db: Session, user_id: Optional[int] = None) -> List[TaskModel]:
        query = db.query(TaskModel)
        if user_id is not None:
            query = query.filter(TaskModel.user_id == str(user_id))
        return query.order_by(TaskModel.submission_time.desc()).all()

    @staticmethod
    def delete_task(db: Session, task_id: str, user_id: Optional[int] = None) -> Optional[Dict[str, Any]]:
        task = TaskManager.get_task(db, task_id, user_id=user_id)
        if not task:
            return None
        details = task.to_dict()
        # Keep the raw path for immediate cleanup when an expired history row is deleted.
        details["output_file"] = task.output_file
        db.query(TaskExecutionModel).filter(TaskExecutionModel.task_id == task_id).delete(synchronize_session=False)
        db.query(TaskLogModel).filter(TaskLogModel.task_id == task_id).delete(synchronize_session=False)
        db.query(AllocationModel).filter(AllocationModel.task_id == task_id).delete(synchronize_session=False)
        db.delete(task)
        db.commit()
        return details

    @staticmethod
    def cleanup_artifact(path: Optional[str]) -> Optional[str]:
        if not path:
            return None

        storage_root = Path("storage").resolve()
        artifact_path = Path(path).resolve()
        allowed_roots = (storage_root / "uploads", storage_root / "results")
        try:
            allowed = any(os.path.commonpath((str(root), str(artifact_path))) == str(root) for root in allowed_roots)
        except ValueError:
            allowed = False

        if not allowed:
            warning = f"Refusing to remove artifact outside task storage: {path}"
            logger.warning(warning)
            return warning

        try:
            artifact_path.unlink(missing_ok=True)
        except OSError as error:
            warning = f"Unable to remove task artifact {path}: {error}"
            logger.exception(warning)
            return warning
        return None

    @staticmethod
    def cleanup_expired_results(db: Session, now: Optional[datetime.datetime] = None) -> int:
        """Delete expired output artifacts while preserving task and execution history."""
        now = now or datetime.datetime.utcnow()
        expired_tasks = db.query(TaskModel).filter(
            TaskModel.status == "COMPLETED",
            TaskModel.output_expires_at.isnot(None),
            TaskModel.output_expires_at <= now,
            TaskModel.output_file.isnot(None),
        ).all()
        cleaned = 0
        for task in expired_tasks:
            executions = db.query(TaskExecutionModel).filter(
                TaskExecutionModel.task_id == task.task_id,
            ).all()
            paths = {path for path in [task.output_file, *(item.output_file for item in executions)] if path}
            warnings = [warning for path in paths if (warning := TaskManager.cleanup_artifact(path))]
            if warnings:
                logger.warning("Unable to expire result for task %s: %s", task.task_id, "; ".join(warnings))
                continue

            task.output_file = None
            for execution in executions:
                execution.output_file = None
            cleaned += 1

        if cleaned:
            db.commit()
        return cleaned
