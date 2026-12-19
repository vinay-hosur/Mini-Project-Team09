from fastapi import FastAPI, Depends, HTTPException
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import func
from sqlalchemy.orm import Session
import asyncio
import json
import logging
import uuid
import os
import datetime

from controller.auth import (
    AuthRequest as AuthRequest,
    JWT_ISSUER as JWT_ISSUER,
    create_session as create_session,
    decode_jwt as decode_jwt,
    encode_jwt as encode_jwt,
    get_current_user,
    hash_pw as hash_pw,
    login as login,
    logout as logout,
    register as register,
    router as auth_router,
    verify_pw as verify_pw,
)
from controller.database import engine, get_db, SessionLocal
from controller.database_migrations import initialize_database
from models.task import (
    TaskModel, UserModel, VirtualNodeModel,
    ScheduleLogModel, ResourceMetricModel,
)
from controller.resource_manager import NODE_SPECS
from controller.task_manager import TaskManager
from controller.scheduler_service import SchedulerService
from controller.scheduling_policy import DEFAULT_TIME_QUANTUM_SECONDS, select_local_policy
from controller.execution_service import ExecutionService, WorkerRejected
from controller.telemetry import record_cluster_snapshot
from controller.task_routes import (
    delete_task as delete_task,
    get_task_artifact as get_task_artifact,
    get_task_details as get_task_details,
    list_tasks as list_tasks,
    router as task_router,
)
from controller.workload_routes import (
    ALLOWED_EXTENSIONS,
    MAX_BATCH_ITEMS,
    resource_manager,
    router as workload_router,
    submit_batch as submit_batch,
    submit_task as submit_task,
)
from tasks.storage import ensure_storage_directories

initialize_database(engine)

app = FastAPI(
    title="Cloud Resource Optimization Platform",
    description="High-level distributed workload orchestrator and performance analytics suite.",
    version="2.0.0"
)

RESULT_CLEANUP_INTERVAL_SECONDS = 300
logger = logging.getLogger(__name__)


def _cleanup_expired_results():
    db = SessionLocal()
    try:
        return TaskManager.cleanup_expired_results(db)
    finally:
        db.close()


async def _result_retention_loop():
    while True:
        await asyncio.sleep(RESULT_CLEANUP_INTERVAL_SECONDS)
        try:
            _cleanup_expired_results()
        except Exception:
            logger.exception("Scheduled result-retention cleanup failed")


@app.on_event("startup")
async def start_result_retention_cleanup():
    try:
        _cleanup_expired_results()
    except Exception:
        logger.exception("Initial result-retention cleanup failed")
    app.state.result_retention_task = asyncio.create_task(_result_retention_loop())


@app.on_event("shutdown")
async def stop_result_retention_cleanup():
    retention_task = getattr(app.state, "result_retention_task", None)
    if retention_task:
        retention_task.cancel()
        try:
            await retention_task
        except asyncio.CancelledError:
            pass

# Enable CORS for frontend and API consumers
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Ensure storage directories exist
ensure_storage_directories()

# Mount static assets if build directory exists
react_dist = os.path.join(os.path.dirname(__file__), "..", "frontend", "dist")
if os.path.exists(react_dist):
    app.mount("/assets", StaticFiles(directory=os.path.join(react_dist, "assets")), name="react_assets")

class AllocationTaskRequest(BaseModel):
    task_id: str = Field(min_length=1, max_length=64)
    task_type: str
    input_size_bytes: int = Field(default=0, ge=0)
    required_cpu_cores: float = Field(default=0.5, gt=0, le=8)
    required_ram_mb: int = Field(default=256, gt=0, le=16384)


class AllocationRequest(BaseModel):
    tasks: list[AllocationTaskRequest] = Field(min_length=1, max_length=MAX_BATCH_ITEMS)
    algorithm: str = "auto"


class WorkerPolicyRequest(BaseModel):
    policy: str
    time_quantum: float = Field(default=2.0, ge=0.1, le=60)


ALLOCATION_CHOICES = {"auto", "first_fit", "min_min", "max_min"}
LOCAL_POLICIES = {"FCFS", "SJF", "RR"}


def validate_dispatch_settings(algorithm: str, policy: str, quantum: float) -> tuple[str, str]:
    normalized_algorithm = (algorithm or "auto").strip().lower().replace("-", "_")
    normalized_policy = (policy or "FCFS").strip().upper().replace("ROUND_ROBIN", "RR")
    if normalized_algorithm not in ALLOCATION_CHOICES:
        raise HTTPException(status_code=400, detail="Choose automatic, First Fit, Min-Min, or Max-Min allocation")
    if normalized_policy not in LOCAL_POLICIES:
        raise HTTPException(status_code=400, detail="Choose FCFS, SJF, or Round Robin worker scheduling")
    if not 0.1 <= quantum <= 60:
        raise HTTPException(status_code=400, detail="The Round Robin time quantum must be from 0.1 to 60 seconds")
    return normalized_algorithm, normalized_policy


@app.get("/")
def read_root():
    """Serves React dashboard when built, or API status in development mode."""
    dist_index = os.path.join(os.path.dirname(__file__), "..", "frontend", "dist", "index.html")
    if os.path.exists(dist_index):
        return FileResponse(dist_index)
    return {
        "status": "online",
        "service": "Cloud Resource Optimization Platform API",
        "docs_url": "/docs",
        "frontend": "React UI runs at http://localhost:5173 (via Vite in frontend)"
    }

app.include_router(auth_router)


@app.get("/api/health")
def api_health():
    return {
        "status": "Cloud Controller is Online",
        "cluster_version": "2.5.0",
        "nodes_configured": len(resource_manager.nodes)
    }

@app.get("/nodes/status")
@app.get("/api/nodes/status")
def get_nodes_status():
    """Returns live CPU, RAM, and status for all cluster worker nodes."""
    resources = resource_manager.get_cluster_resources()
    record_cluster_snapshot(resources)
    return resources


@app.post("/api/allocate")
def allocate_tasks(
    request: AllocationRequest,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    task_ids = [item.task_id for item in request.tasks]
    if len(task_ids) != len(set(task_ids)):
        raise HTTPException(status_code=400, detail="Each allocation task must have a unique task ID")
    unsupported = next((item.task_type for item in request.tasks if item.task_type not in ALLOWED_EXTENSIONS), None)
    if unsupported:
        raise HTTPException(status_code=400, detail=f"Unsupported workload type: {unsupported}")
    resources = resource_manager.get_cluster_resources()
    record_cluster_snapshot(resources)
    active = db.query(TaskModel).filter(TaskModel.status.in_(["SUBMITTED", "QUEUED", "READY", "RUNNING", "PAUSED"])).all()
    jobs = [
        {
            **item.model_dump(),
            "input_file": None,
            "allocation_algorithm": "auto",
            "local_policy": select_local_policy(item.task_type, None, item.input_size_bytes),
            "time_quantum": DEFAULT_TIME_QUANTUM_SECONDS,
        }
        for item in request.tasks
    ]
    try:
        assignments = SchedulerService.schedule_batch(jobs, resources, active)
    except RuntimeError as error:
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        raise HTTPException(status_code=400, detail=str(error)) from error
    batch_id = f"A-{uuid.uuid4().hex[:10].upper()}"
    algorithms = {assignment["algorithm"] for assignment in assignments.values()}
    db.add(ScheduleLogModel(
        batch_id=batch_id,
        algorithm=next(iter(algorithms)) if len(algorithms) == 1 else "mixed",
        task_count=len(assignments),
        assignments_json=json.dumps(assignments),
    ))
    db.commit()
    return {"batch_id": batch_id, "assignments": assignments}


@app.post("/api/workers/{node_id}/scheduling-policy")
def configure_worker_policy(
    node_id: str,
    request: WorkerPolicyRequest,
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    policy = request.policy.strip().upper().replace("ROUND_ROBIN", "RR")
    quantum = request.time_quantum if policy == "RR" else 2.0
    if node_id not in resource_manager.tcp_nodes:
        raise HTTPException(status_code=404, detail="Worker not found")
    if policy not in LOCAL_POLICIES:
        raise HTTPException(status_code=400, detail="Choose FCFS, SJF, or Round Robin")
    try:
        ExecutionService.configure_worker(resource_manager.tcp_nodes[node_id], policy, quantum)
    except (OSError, TimeoutError) as error:
        raise HTTPException(status_code=503, detail="The worker is unavailable") from error
    except WorkerRejected as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    except RuntimeError as error:
        raise HTTPException(status_code=409, detail=str(error)) from error
    node = db.query(VirtualNodeModel).filter(VirtualNodeModel.node_id == node_id).first()
    if not node:
        specs = NODE_SPECS[node_id]
        node = VirtualNodeModel(node_id=node_id, role=specs.get("role", "Primary"), cpu_cores=specs["cpu_cores"], total_ram_gb=specs["total_ram_gb"])
        db.add(node)
    node.scheduling_policy = policy
    node.updated_at = datetime.datetime.utcnow()
    db.commit()
    return {"node_id": node_id, "policy": policy, "time_quantum": quantum}

app.include_router(workload_router)


@app.get("/api/reports")
def task_reports(db: Session = Depends(get_db), current_user: UserModel = Depends(get_current_user)):
    """Summarize owner-scoped executions and recent worker resource history."""
    query = db.query(TaskModel).filter(TaskModel.user_id == str(current_user.id))
    totals = query.count()
    completed = query.filter(TaskModel.status == "COMPLETED").count()
    failed = query.filter(TaskModel.status.in_(["FAILED", "DISPATCH_FAILED"])).count()
    averages = db.query(
        func.avg(TaskModel.waiting_time),
        func.avg(TaskModel.turnaround_time),
        func.avg(TaskModel.execution_time),
    ).filter(TaskModel.user_id == str(current_user.id), TaskModel.status == "COMPLETED").one()
    workload_mix = db.query(TaskModel.task_type, func.count(TaskModel.task_id)).filter(
        TaskModel.user_id == str(current_user.id),
    ).group_by(TaskModel.task_type).all()
    latest_metrics = {}
    for node_id in resource_manager.nodes:
        samples = db.query(ResourceMetricModel).filter(
            ResourceMetricModel.node_id == node_id,
        ).order_by(ResourceMetricModel.sampled_at.desc()).limit(30).all()
        latest_metrics[node_id] = [
            {"sampled_at": sample.sampled_at.isoformat(), "cpu_usage": sample.cpu_usage,
             "ram_usage": sample.ram_usage, "queue_length": sample.queue_length,
             "active_jobs": sample.active_jobs}
            for sample in reversed(samples)
        ]
    return {
        "summary": {
            "total_tasks": totals,
            "completed": completed,
            "failed": failed,
            "success_rate": round(completed * 100 / totals, 1) if totals else 0.0,
            "average_waiting_time": round(float(averages[0] or 0.0), 3),
            "average_turnaround_time": round(float(averages[1] or 0.0), 3),
            "average_execution_time": round(float(averages[2] or 0.0), 3),
        },
        "workload_mix": {task_type: count for task_type, count in workload_mix},
        "worker_resource_history": latest_metrics,
    }


app.include_router(task_router)
