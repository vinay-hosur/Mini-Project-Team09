import datetime
import json
import os
import uuid
from pathlib import Path

from fastapi import APIRouter, BackgroundTasks, Depends, File, Form, HTTPException, UploadFile
from sqlalchemy.orm import Session

from controller.auth import get_current_user
from controller.database import get_db
from controller.execution_service import DispatchFailure, ExecutionService, WorkerRejected
from controller.resource_manager import ResourceManager
from controller.scheduler_service import SchedulerService
from controller.scheduling_policy import DEFAULT_TIME_QUANTUM_SECONDS, select_local_policy
from controller.task_manager import TaskManager
from controller.telemetry import record_cluster_snapshot
from models.task import AllocationModel, ScheduleLogModel, TaskLogModel, TaskModel, UserModel, VirtualNodeModel
from tasks.storage import UPLOADS_DIR


router = APIRouter()
resource_manager = ResourceManager()

# Format validation rules per task
ALLOWED_EXTENSIONS = {
    "data_preprocessing": [".csv"],
    "csv_json_converter": [".csv", ".json"],
    "image_optimizer": [".png", ".jpg", ".jpeg", ".webp"],
    "pdf_brief": [".pdf"],
    "file_integrity": [],
    "qr_generator": [],
}

MAX_UPLOAD_BYTES = 20 * 1024 * 1024
MAX_BATCH_ITEMS = 50
MAX_BATCH_FILES = 50
MAX_BATCH_BYTES = 100 * 1024 * 1024


def prepare_workers_for_policy(node_ids: set[str], policy: str, quantum: float, resources: dict, active_tasks: list) -> None:
    """Configure selected E1 queues before E4 records work against them."""
    active_statuses = {"SUBMITTED", "QUEUED", "READY", "RUNNING", "PAUSED"}
    for node_id in sorted(node_ids):
        node = resources[node_id]
        has_live_work = int(node.get("queue_length", 0)) > 0 or int(node.get("active_jobs", 0)) > 0
        if has_live_work and node.get("scheduling_policy", "FCFS") != policy:
            raise HTTPException(status_code=409, detail=f"{node_id} is busy using {node.get('scheduling_policy', 'FCFS')}; wait for its queue to empty before changing policy")
        conflicting_task = next((
            task for task in active_tasks
            if task.assigned_node == node_id
            and task.status in active_statuses
            and (
                task.local_policy != policy
                or (policy == "RR" and float(task.time_quantum or 2.0) != quantum)
            )
        ), None)
        if conflicting_task:
            raise HTTPException(status_code=409, detail=f"{node_id} has queued work using {conflicting_task.local_policy}; wait for its queue to empty before changing policy")
        try:
            ExecutionService.configure_worker(resource_manager.tcp_nodes[node_id], policy, quantum)
        except (WorkerRejected, RuntimeError) as error:
            raise HTTPException(status_code=409, detail=str(error)) from error
        except (OSError, TimeoutError, DispatchFailure) as error:
            raise HTTPException(status_code=503, detail=f"{node_id} could not confirm its scheduling policy") from error


@router.post("/tasks/submit")
@router.post("/api/tasks/submit")
async def submit_task(
    background_tasks: BackgroundTasks,
    task_type: str = Form(...),
    file: UploadFile = File(None),
    qr_content: str = Form(""),
    allocation_algorithm: str = Form("auto"),
    local_policy: str = Form("FCFS"),
    time_quantum: float = Form(2.0),
    required_cpu_cores: float = Form(0.5),
    required_ram_mb: int = Form(256),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    valid_task_types = list(ALLOWED_EXTENSIONS.keys())
    if task_type not in valid_task_types:
        raise HTTPException(
            status_code=400,
            detail=f"Invalid task type '{task_type}'. Allowed types: {', '.join(valid_task_types)}"
        )
    # Allocation and worker-queue policies are selected from each workload's
    # input. Keep the legacy form fields accepted for older clients, but do not
    # let a request override the scheduler's decision.
    allocation_algorithm, local_policy = "auto", "FCFS"
    time_quantum = DEFAULT_TIME_QUANTUM_SECONDS
    if not 0 < required_cpu_cores <= 8 or not 0 < required_ram_mb <= 16384:
        raise HTTPException(status_code=400, detail="Choose a CPU requirement up to 8 cores and memory up to 16,384 MB")

    input_file_path = None
    if task_type == "qr_generator":
        content = normalize_qr_url(qr_content)

        task_id = f"T-{uuid.uuid4().hex[:6].upper()}"
        UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
        input_file_path = f"{UPLOADS_DIR.as_posix()}/{task_id}_link.txt"
        with open(input_file_path, "w", encoding="utf-8") as link_file:
            link_file.write(content)
    elif file and file.filename:
        _, ext = os.path.splitext(file.filename.lower())
        allowed = ALLOWED_EXTENSIONS[task_type]
        if allowed and ext not in allowed:
            raise HTTPException(
                status_code=400,
                detail=f"Invalid file format '{ext}' for {task_type.replace('_', ' ').title()}. Only {', '.join(allowed)} files are accepted."
            )

        task_id = f"T-{uuid.uuid4().hex[:6].upper()}"
        safe_filename = safe_upload_name(file.filename, ext)
        input_file_path = f"{UPLOADS_DIR.as_posix()}/{task_id}_{safe_filename}"
        with open(input_file_path, "wb") as buffer:
            contents = await file.read(MAX_UPLOAD_BYTES + 1)
            if len(contents) > MAX_UPLOAD_BYTES:
                os.remove(input_file_path)
                raise HTTPException(status_code=413, detail="Uploads must be 20 MB or smaller")
            buffer.write(contents)
    else:
        raise HTTPException(status_code=400, detail="Choose an input file for this workload")

    input_size_bytes = Path(input_file_path).stat().st_size if input_file_path and Path(input_file_path).exists() else 0
    local_policy = select_local_policy(task_type, input_file_path, input_size_bytes)

    available_nodes = resource_manager.get_cluster_resources()
    record_cluster_snapshot(available_nodes)

    try:
        active_queue = db.query(TaskModel).filter(TaskModel.status.in_(["SUBMITTED", "QUEUED", "READY", "RUNNING", "PAUSED"])).all()
        assignment = SchedulerService.schedule_batch(
            [{
                "task_id": task_id,
                "task_type": task_type,
                "input_file": input_file_path,
                "input_size_bytes": input_size_bytes,
                "required_cpu_cores": required_cpu_cores,
                "required_ram_mb": required_ram_mb,
                "allocation_algorithm": "auto",
                "local_policy": local_policy,
                "time_quantum": time_quantum,
            }],
            available_nodes,
            active_queue,
        )[task_id]
        selected_algo = assignment["algorithm"]
        selected_node = assignment["assigned_node"]
        queue_position = assignment["queue_position"]
    except RuntimeError as error:
        if input_file_path and os.path.exists(input_file_path):
            os.remove(input_file_path)
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        if input_file_path and os.path.exists(input_file_path):
            os.remove(input_file_path)
        raise HTTPException(status_code=400, detail=str(error)) from error

    try:
        local_policy = assignment["local_policy"]
        time_quantum = float(assignment["time_quantum"])
        prepare_workers_for_policy({selected_node}, local_policy, time_quantum, available_nodes, active_queue)
    except HTTPException:
        TaskManager.cleanup_artifact(input_file_path)
        raise

    try:
        TaskManager.create_task(
            db=db,
            task_id=task_id,
            task_type=task_type,
            algorithm=selected_algo,
            input_file=input_file_path,
            user_id=current_user.id,
            local_policy=local_policy,
            time_quantum=time_quantum,
            required_cpu_cores=required_cpu_cores,
            required_ram_mb=required_ram_mb,
            estimated_execution_time=assignment["estimated_execution_time"],
            input_size_bytes=input_size_bytes,
            commit=False,
        )
        db.add(AllocationModel(
            task_id=task_id,
            node_id=selected_node,
            algorithm=selected_algo,
            estimated_execution_time=assignment["estimated_execution_time"],
            queue_position=queue_position,
        ))
        worker = db.query(VirtualNodeModel).filter(VirtualNodeModel.node_id == selected_node).first()
        if worker:
            worker.scheduling_policy = local_policy
            worker.updated_at = datetime.datetime.utcnow()
        batch_id = f"B-{uuid.uuid4().hex[:8].upper()}"
        db.add(ScheduleLogModel(
            batch_id=batch_id,
            algorithm=selected_algo,
            task_count=1,
            assignments_json=json.dumps({task_id: assignment}),
        ))
        TaskManager.update_status(db, task_id, "QUEUED", {
            "assigned_node": selected_node,
            "queue_position": queue_position,
            "scheduling_time": datetime.datetime.utcnow(),
        })
    except Exception as error:
        db.rollback()
        TaskManager.cleanup_artifact(input_file_path)
        raise HTTPException(status_code=500, detail="The workload could not be recorded") from error

    node_url = resource_manager.tcp_nodes.get(selected_node, "tcp://localhost:9001")
    background_tasks.add_task(
        ExecutionService.dispatch_to_node,
        node_url=node_url,
        task_id=task_id,
        task_type=task_type,
        input_file=input_file_path,
        local_policy=local_policy,
        time_quantum=time_quantum,
        estimated_execution_time=assignment["estimated_execution_time"],
        queue_position=queue_position,
    )

    return {
        "message": "Task validated, optimized, and dispatched!",
        "task_id": task_id,
        "task_type": task_type,
        "assigned_node": selected_node,
        "algorithm": selected_algo,
        "local_policy": local_policy,
        "time_quantum": time_quantum,
        "estimated_execution_time": assignment["estimated_execution_time"],
        "queue_position": queue_position,
        "status": "QUEUED"
    }


def normalize_qr_url(value: str) -> str:
    content = (value or "").strip()
    if not content or len(content) > 2048:
        raise HTTPException(status_code=400, detail="Enter a URL up to 2,048 characters long")
    if any(character.isspace() or ord(character) < 32 for character in content):
        raise HTTPException(status_code=400, detail="The URL cannot contain spaces or control characters")
    from urllib.parse import urlsplit

    lower_content = content.lower()
    if not lower_content.startswith(("http://", "https://")):
        authority = content.split("/", 1)[0]
        port_suffix = authority.rsplit(":", 1)[-1] if ":" in authority else ""
        if "://" in content or (":" in authority and not port_suffix.isdigit()):
            raise HTTPException(status_code=400, detail="Enter a valid http or https URL")
        content = f"https://{content}"
    if len(content) > 2048:
        raise HTTPException(status_code=400, detail="Enter a URL up to 2,048 characters long")
    try:
        parsed_url = urlsplit(content)
        parsed_url.port
    except ValueError as error:
        raise HTTPException(status_code=400, detail="Enter a valid http or https URL") from error
    if parsed_url.scheme.lower() not in {"http", "https"} or not parsed_url.hostname or parsed_url.username or parsed_url.password:
        raise HTTPException(status_code=400, detail="Enter a valid http or https URL")
    return content


def safe_upload_name(filename: str | None, extension: str) -> str:
    original_name = Path(filename or f"upload{extension}").name
    cleaned = "".join(character if character.isalnum() or character in "._-" else "_" for character in original_name).strip("._")
    return (cleaned or f"upload{extension}")[-180:]


@router.post("/tasks/submit-batch")
@router.post("/api/tasks/submit-batch")
async def submit_batch(
    background_tasks: BackgroundTasks,
    manifest: str = Form(...),
    files: list[UploadFile] = File(default=[]),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    """Validate, schedule, and queue a mixed batch of independent workloads."""
    try:
        manifest_data = json.loads(manifest)
    except (TypeError, json.JSONDecodeError) as error:
        raise HTTPException(status_code=400, detail="The workload batch is not valid JSON") from error
    if isinstance(manifest_data, dict):
        jobs = manifest_data.get("jobs")
        try:
            required_cpu_cores = float(manifest_data.get("required_cpu_cores", 0.5))
            required_ram_mb = int(manifest_data.get("required_ram_mb", 256))
        except (TypeError, ValueError) as error:
            raise HTTPException(status_code=400, detail="Batch resource and scheduling settings must use valid numeric values") from error
    else:
        jobs = manifest_data
        required_cpu_cores, required_ram_mb = 0.5, 256
    time_quantum = DEFAULT_TIME_QUANTUM_SECONDS
    if not 0 < required_cpu_cores <= 8 or not 0 < required_ram_mb <= 16384:
        raise HTTPException(status_code=400, detail="Choose a CPU requirement up to 8 cores and memory up to 16,384 MB")
    if not isinstance(jobs, list) or not jobs:
        raise HTTPException(status_code=400, detail="Add at least one workload to the batch")
    if len(jobs) > MAX_BATCH_ITEMS or len(files) > MAX_BATCH_FILES:
        raise HTTPException(status_code=413, detail=f"A batch can contain up to {MAX_BATCH_ITEMS} workloads")

    normalized_jobs = []
    referenced_files = []
    total_bytes = 0
    for index, job in enumerate(jobs):
        if not isinstance(job, dict):
            raise HTTPException(status_code=400, detail=f"Workload {index + 1} is invalid")
        task_type = job.get("task_type")
        if task_type not in ALLOWED_EXTENSIONS:
            raise HTTPException(status_code=400, detail=f"Workload {index + 1} uses an unsupported task")
        task_id = f"T-{uuid.uuid4().hex[:6].upper()}"
        input_path = None
        if task_type == "qr_generator":
            content = normalize_qr_url(job.get("qr_content", ""))
            normalized_jobs.append({"task_id": task_id, "task_type": task_type, "qr_content": content, "input_path": None, "upload": None, "content": None, "allocation_algorithm": "auto"})
        else:
            file_index = job.get("file_index")
            if isinstance(file_index, bool) or not isinstance(file_index, int) or not 0 <= file_index < len(files):
                raise HTTPException(status_code=400, detail=f"Choose one valid input file for workload {index + 1}")
            referenced_files.append(file_index)
            upload = files[file_index]
            extension = Path(upload.filename or "").suffix.lower()
            allowed = ALLOWED_EXTENSIONS[task_type]
            if allowed and extension not in allowed:
                accepted = ", ".join(allowed)
                raise HTTPException(status_code=400, detail=f"File {Path(upload.filename or 'input').name} is not supported by {task_type.replace('_', ' ')}. Choose {accepted}.")
            content = await upload.read(MAX_UPLOAD_BYTES + 1)
            if len(content) > MAX_UPLOAD_BYTES:
                raise HTTPException(status_code=413, detail=f"{Path(upload.filename or 'This file').name} exceeds the 20 MB per-file limit")
            total_bytes += len(content)
            if total_bytes > MAX_BATCH_BYTES:
                raise HTTPException(status_code=413, detail="A batch can contain up to 100 MB of files")
            normalized_jobs.append({"task_id": task_id, "task_type": task_type, "input_path": None, "upload": upload, "content": content, "allocation_algorithm": "auto"})
            continue

    if sorted(referenced_files) != list(range(len(files))):
        raise HTTPException(status_code=400, detail="Each selected file must belong to exactly one workload")

    UPLOADS_DIR.mkdir(parents=True, exist_ok=True)
    try:
        for job in normalized_jobs:
            if job["task_type"] == "qr_generator":
                job["input_path"] = f"{UPLOADS_DIR.as_posix()}/{job['task_id']}_link.txt"
                Path(job["input_path"]).write_text(job["qr_content"], encoding="utf-8")
            if job.get("upload"):
                extension = Path(job["upload"].filename or "").suffix.lower()
                name = safe_upload_name(job["upload"].filename, extension)
                job["input_path"] = f"{UPLOADS_DIR.as_posix()}/{job['task_id']}_{name}"
                Path(job["input_path"]).write_bytes(job["content"])
    except OSError as error:
        for job in normalized_jobs:
            if job.get("input_path") and os.path.exists(job["input_path"]):
                os.remove(job["input_path"])
        raise HTTPException(status_code=500, detail="The batch inputs could not be saved") from error

    for job in normalized_jobs:
        input_size_bytes = Path(job["input_path"]).stat().st_size if job.get("input_path") else len(job.get("qr_content", "").encode("utf-8"))
        job["local_policy"] = select_local_policy(job["task_type"], job.get("input_path"), input_size_bytes)
        job["time_quantum"] = time_quantum

    scheduling_jobs = [
        {
            "task_id": job["task_id"],
            "task_type": job["task_type"],
            "input_file": job["input_path"],
            "input_size_bytes": Path(job["input_path"]).stat().st_size if job.get("input_path") else len(job.get("qr_content", "").encode("utf-8")),
            "required_cpu_cores": float(job.get("required_cpu_cores", required_cpu_cores)),
            "required_ram_mb": int(job.get("required_ram_mb", required_ram_mb)),
            "allocation_algorithm": job["allocation_algorithm"],
            "local_policy": job["local_policy"],
            "time_quantum": job["time_quantum"],
        }
        for job in normalized_jobs
    ]
    try:
        available_nodes = resource_manager.get_cluster_resources()
        record_cluster_snapshot(available_nodes)
        active_queue = db.query(TaskModel).filter(TaskModel.status.in_(["SUBMITTED", "QUEUED", "READY", "RUNNING", "PAUSED"])).all()
        assignments = SchedulerService.schedule_batch(scheduling_jobs, available_nodes, active_queue)
    except RuntimeError as error:
        for job in normalized_jobs:
            if job.get("input_path") and os.path.exists(job["input_path"]):
                os.remove(job["input_path"])
        raise HTTPException(status_code=503, detail=str(error)) from error
    except ValueError as error:
        for job in normalized_jobs:
            if job.get("input_path") and os.path.exists(job["input_path"]):
                os.remove(job["input_path"])
        raise HTTPException(status_code=400, detail=str(error)) from error

    try:
        policy_by_node = {}
        for assignment in assignments.values():
            node_id = assignment["assigned_node"]
            policy = assignment["local_policy"]
            existing_policy = policy_by_node.setdefault(node_id, policy)
            if existing_policy != policy:
                raise HTTPException(status_code=409, detail=f"{node_id} cannot run mixed worker queue policies in one batch")
        for node_id, policy in policy_by_node.items():
            prepare_workers_for_policy(
                {node_id}, policy, DEFAULT_TIME_QUANTUM_SECONDS,
                available_nodes, active_queue,
            )
    except HTTPException:
        for job in normalized_jobs:
            if job.get("input_path") and os.path.exists(job["input_path"]):
                os.remove(job["input_path"])
        raise

    submitted_at = datetime.datetime.utcnow()
    records = []
    dispatch_jobs = []
    batch_id = f"B-{uuid.uuid4().hex[:8].upper()}"
    try:
        for job in normalized_jobs:
            assignment = assignments[job["task_id"]]
            node_url = resource_manager.tcp_nodes.get(assignment["assigned_node"], "tcp://localhost:9001")
            size_bytes = Path(job["input_path"]).stat().st_size if job.get("input_path") else len(job.get("qr_content", "").encode("utf-8"))
            record = TaskModel(
                task_id=job["task_id"],
                task_type=job["task_type"],
                algorithm=assignment["algorithm"],
                local_policy=assignment["local_policy"],
                time_quantum=assignment["time_quantum"],
                status="QUEUED",
                assigned_node=assignment["assigned_node"],
                queue_position=assignment["queue_position"],
                estimated_execution_time=assignment["estimated_execution_time"],
                input_size_bytes=size_bytes,
                required_cpu_cores=required_cpu_cores,
                required_ram_mb=required_ram_mb,
                input_file=job["input_path"],
                user_id=str(current_user.id),
                submission_time=submitted_at,
                scheduling_time=submitted_at,
            )
            records.append(record)
            db.add(TaskLogModel(task_id=job["task_id"], status="SUBMITTED", message="Workload accepted by E4."))
            db.add(TaskLogModel(task_id=job["task_id"], status="QUEUED", message="Allocation recorded; waiting in the worker queue."))
            db.add(AllocationModel(
                task_id=job["task_id"], node_id=assignment["assigned_node"],
                algorithm=assignment["algorithm"],
                estimated_execution_time=assignment["estimated_execution_time"],
                queue_position=assignment["queue_position"],
            ))
            dispatch_jobs.append({
                "node_url": node_url,
                "task_id": job["task_id"],
                "task_type": job["task_type"],
                "input_file": job["input_path"],
                "queue_position": assignment["queue_position"],
                "local_policy": assignment["local_policy"],
                "time_quantum": assignment["time_quantum"],
                "estimated_execution_time": assignment["estimated_execution_time"],
            })
        db.add_all(records)
        algorithms = {assignment["algorithm"] for assignment in assignments.values()}
        db.add(ScheduleLogModel(
            batch_id=batch_id,
            algorithm=next(iter(algorithms)) if len(algorithms) == 1 else "mixed",
            task_count=len(records),
            assignments_json=json.dumps(assignments),
        ))
        for node_id in {assignment["assigned_node"] for assignment in assignments.values()}:
            worker = db.query(VirtualNodeModel).filter(VirtualNodeModel.node_id == node_id).first()
            if worker:
                worker.scheduling_policy = policy_by_node[node_id]
                worker.updated_at = submitted_at
        db.commit()
    except Exception:
        db.rollback()
        for job in normalized_jobs:
            if job.get("input_path") and os.path.exists(job["input_path"]):
                os.remove(job["input_path"])
        raise

    parallel_workers = len({job["node_url"] for job in dispatch_jobs})
    dispatch_jobs.sort(key=lambda job: (job["queue_position"], job["task_id"]))
    background_tasks.add_task(
        ExecutionService.dispatch_batch,
        dispatch_jobs,
        max(1, parallel_workers),
    )
    return {
        "batch_id": batch_id,
        "message": f"{len(records)} workloads queued across {parallel_workers} worker(s)",
        "tasks": [record.to_dict() for record in records],
    }
