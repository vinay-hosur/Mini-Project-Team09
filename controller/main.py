from fastapi import FastAPI, UploadFile, File, Form, Depends, HTTPException, BackgroundTasks, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field
from sqlalchemy import inspect, text, func
from sqlalchemy.orm import Session
import asyncio
import base64
import hmac
import json
import logging
import uuid
import os
import hashlib
import datetime
import re
import secrets
import time
from pathlib import Path

from controller.database import engine, get_db, SessionLocal
from models.task import (
    Base, TaskModel, UserModel, UserSessionModel, VirtualNodeModel,
    AllocationModel, ScheduleLogModel, ResourceMetricModel, TaskExecutionModel,
    TaskLogModel,
)
from controller.resource_manager import ResourceManager, NODE_SPECS
from controller.task_manager import TaskManager, RESULT_RETENTION
from controller.scheduler_service import SchedulerService
from controller.scheduling_policy import DEFAULT_TIME_QUANTUM_SECONDS, select_local_policy
from controller.execution_service import ExecutionService, WorkerRejected, DispatchFailure
from controller.telemetry import record_cluster_snapshot

# Create database tables
Base.metadata.create_all(bind=engine)
if "user_id" not in {column["name"] for column in inspect(engine).get_columns("tasks")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE tasks ADD COLUMN user_id VARCHAR(64)"))
if "name" not in {column["name"] for column in inspect(engine).get_columns("users")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE users ADD COLUMN name VARCHAR(100)"))
if "queue_position" not in {column["name"] for column in inspect(engine).get_columns("tasks")}:
    with engine.begin() as connection:
        connection.execute(text("ALTER TABLE tasks ADD COLUMN queue_position INTEGER"))
TASK_MIGRATIONS = {
    "local_policy": "VARCHAR(16) NOT NULL DEFAULT 'FCFS'",
    "time_quantum": "FLOAT NOT NULL DEFAULT 2.0",
    "estimated_execution_time": "FLOAT DEFAULT 0.0",
    "input_size_bytes": "INTEGER DEFAULT 0",
    "required_cpu_cores": "FLOAT DEFAULT 0.0",
    "required_ram_mb": "INTEGER DEFAULT 0",
    "turnaround_time": "FLOAT DEFAULT 0.0",
    "output_expires_at": "DATETIME",
}
task_columns = {column["name"] for column in inspect(engine).get_columns("tasks")}
with engine.begin() as connection:
    for column, sql_type in TASK_MIGRATIONS.items():
        if column not in task_columns:
            connection.execute(text(f"ALTER TABLE tasks ADD COLUMN {column} {sql_type}"))

# Give pre-retention results the same seven-day window, based on their completion time.
_retention_migration_db = SessionLocal()
try:
    legacy_results = _retention_migration_db.query(TaskModel).filter(
        TaskModel.status == "COMPLETED",
        TaskModel.output_file.isnot(None),
        TaskModel.output_expires_at.is_(None),
    ).all()
    for legacy_task in legacy_results:
        finished_at = legacy_task.completion_time or legacy_task.submission_time or datetime.datetime.utcnow()
        legacy_task.output_expires_at = finished_at + RESULT_RETENTION
    if legacy_results:
        _retention_migration_db.commit()
finally:
    _retention_migration_db.close()

_seed_db = SessionLocal()
try:
    for node_id, specs in NODE_SPECS.items():
        if not _seed_db.query(VirtualNodeModel).filter(VirtualNodeModel.node_id == node_id).first():
            _seed_db.add(VirtualNodeModel(
                node_id=node_id,
                role=specs.get("role", "Primary"),
                cpu_cores=specs["cpu_cores"],
                total_ram_gb=specs["total_ram_gb"],
                status="Offline",
                scheduling_policy="FCFS",
            ))
    _seed_db.commit()
finally:
    _seed_db.close()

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
os.makedirs("storage/uploads", exist_ok=True)
os.makedirs("storage/results", exist_ok=True)
os.makedirs("storage/processing", exist_ok=True)

# Mount static assets if build directory exists
react_dist = os.path.join(os.path.dirname(__file__), "..", "frontend", "dist")
if os.path.exists(react_dist):
    app.mount("/assets", StaticFiles(directory=os.path.join(react_dist, "assets")), name="react_assets")

# Initialize Resource Manager
resource_manager = ResourceManager()
auth_scheme = HTTPBearer(auto_error=False)
SESSION_DURATION = datetime.timedelta(days=30)
PASSWORD_HASH_ITERATIONS = 310_000
JWT_ISSUER = "cloudcluster"


def load_jwt_secret() -> bytes:
    """Use an explicitly configured secret, or create a persistent local key."""
    configured = os.getenv("CLOUDCLUSTER_JWT_SECRET")
    if configured:
        if len(configured.encode("utf-8")) < 32:
            raise RuntimeError("CLOUDCLUSTER_JWT_SECRET must contain at least 32 bytes")
        return configured.encode("utf-8")

    secret_path = Path(os.getenv("CLOUDCLUSTER_JWT_SECRET_FILE") or (Path(__file__).resolve().parent.parent / ".jwt-secret"))
    secret_path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with secret_path.open("xb") as secret_file:
            secret_file.write(secrets.token_urlsafe(48).encode("ascii"))
    except FileExistsError:
        pass
    secret = secret_path.read_bytes().strip()
    if len(secret) < 32:
        raise RuntimeError(f"JWT signing key at {secret_path} is invalid")
    return secret


JWT_SECRET = load_jwt_secret()


def _b64url_encode(value: bytes) -> str:
    return base64.urlsafe_b64encode(value).rstrip(b"=").decode("ascii")


def _b64url_decode(value: str) -> bytes:
    return base64.urlsafe_b64decode(value + "=" * (-len(value) % 4))


def encode_jwt(claims: dict) -> str:
    header = {"alg": "HS256", "typ": "JWT"}
    signing_input = ".".join((
        _b64url_encode(json.dumps(header, separators=(",", ":"), sort_keys=True).encode("utf-8")),
        _b64url_encode(json.dumps(claims, separators=(",", ":"), sort_keys=True).encode("utf-8")),
    ))
    signature = hmac.new(JWT_SECRET, signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url_encode(signature)}"


def decode_jwt(token: str) -> dict:
    parts = token.split(".")
    if len(parts) != 3:
        raise ValueError("Malformed JWT")
    header = json.loads(_b64url_decode(parts[0]))
    claims = json.loads(_b64url_decode(parts[1]))
    if not isinstance(header, dict) or header.get("alg") != "HS256" or header.get("typ") != "JWT":
        raise ValueError("Unsupported JWT header")
    signing_input = f"{parts[0]}.{parts[1]}"
    expected = hmac.new(JWT_SECRET, signing_input.encode("ascii"), hashlib.sha256).digest()
    supplied = _b64url_decode(parts[2])
    if not hmac.compare_digest(expected, supplied) or not isinstance(claims, dict):
        raise ValueError("Invalid JWT signature")
    return claims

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

def hash_pw(pw: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", pw.encode("utf-8"), salt, PASSWORD_HASH_ITERATIONS)
    return f"pbkdf2_sha256${PASSWORD_HASH_ITERATIONS}${_b64url_encode(salt)}${_b64url_encode(digest)}"


def verify_pw(pw: str, stored_hash: str) -> bool:
    if stored_hash.startswith("pbkdf2_sha256$"):
        try:
            algorithm, rounds, salt, expected = stored_hash.split("$", 3)
            if algorithm != "pbkdf2_sha256":
                return False
            actual = hashlib.pbkdf2_hmac(
                "sha256", pw.encode("utf-8"), _b64url_decode(salt), int(rounds)
            )
            return hmac.compare_digest(_b64url_encode(actual), expected)
        except (ValueError, TypeError):
            return False
    # Existing accounts used a plain SHA-256 digest; verify it once and upgrade on login.
    return hmac.compare_digest(hashlib.sha256(pw.encode("utf-8")).hexdigest(), stored_hash)


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(auth_scheme),
    db: Session = Depends(get_db)
) -> UserModel:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required",
            headers={"WWW-Authenticate": "Bearer"},
        )

    try:
        claims = decode_jwt(credentials.credentials)
        now = int(time.time())
        if (
            claims.get("iss") != JWT_ISSUER
            or not isinstance(claims.get("sub"), str)
            or not isinstance(claims.get("exp"), int)
            or claims["exp"] <= now
            or not isinstance(claims.get("iat"), int)
            or claims["iat"] > now + 60
            or not claims.get("jti")
        ):
            raise ValueError("Invalid JWT claims")
    except (ValueError, TypeError, json.JSONDecodeError, UnicodeDecodeError):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid",
            headers={"WWW-Authenticate": "Bearer"},
        )

    token_hash = hashlib.sha256(credentials.credentials.encode("utf-8")).hexdigest()
    session = db.query(UserSessionModel).filter(UserSessionModel.token_hash == token_hash).first()
    if not session or session.expires_at <= datetime.datetime.utcnow():
        if session:
            db.delete(session)
            db.commit()
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session expired or invalid",
            headers={"WWW-Authenticate": "Bearer"},
        )

    user = db.query(UserModel).filter(UserModel.id == session.user_id).first()
    if not user or str(user.id) != claims["sub"]:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Session user no longer exists",
            headers={"WWW-Authenticate": "Bearer"},
        )
    return user


def create_session(db: Session, user: UserModel) -> str:
    now = int(time.time())
    expires_at = now + int(SESSION_DURATION.total_seconds())
    token = encode_jwt({
        "iss": JWT_ISSUER,
        "sub": str(user.id),
        "username": user.username,
        "name": user.name or user.username,
        "role": user.role or "Cloud Engineer",
        "iat": now,
        "exp": expires_at,
        "jti": secrets.token_urlsafe(18),
    })
    session = UserSessionModel(
        token_hash=hashlib.sha256(token.encode("utf-8")).hexdigest(),
        user_id=user.id,
        expires_at=datetime.datetime.fromtimestamp(expires_at, datetime.timezone.utc).replace(tzinfo=None),
    )
    db.add(session)
    db.commit()
    return token


class AuthRequest(BaseModel):
    username: str | None = None
    name: str | None = None
    password: str
    email: str | None = None
    role: str | None = "Cloud Engineer"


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

# Authentication Endpoints
@app.post("/api/auth/register")
def register(user_data: AuthRequest, db: Session = Depends(get_db)):
    display_name = (user_data.name or user_data.username or "").strip()
    email = (user_data.email or (f"{user_data.username}@cloud.local" if user_data.username else "")).strip().lower()
    if not display_name or not email or not user_data.password:
        raise HTTPException(status_code=400, detail="Your name, email address, and password are required")
    if len(display_name) > 100:
        raise HTTPException(status_code=400, detail="Your name must be 100 characters or fewer")
    if len(email) > 128 or not re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@]+", email):
        raise HTTPException(status_code=400, detail="Enter a valid email address")
    if len(user_data.password) < 12:
        raise HTTPException(status_code=400, detail="Use a passphrase with at least 12 characters")
    if len(user_data.password) > 128:
        raise HTTPException(status_code=400, detail="Your passphrase must be 128 characters or fewer")

    requested_username = (user_data.username or "").strip()
    existing_query = db.query(UserModel).filter(UserModel.email == email)
    if requested_username:
        existing_query = db.query(UserModel).filter(
            (UserModel.username == requested_username) | (UserModel.email == email)
        )
    existing = existing_query.first()
    if existing:
        raise HTTPException(status_code=400, detail="An account with this email address already exists")

    username = requested_username or re.sub(r"[^a-z0-9_.-]+", "-", email.split("@", 1)[0].lower()).strip(".-_")[:56] or "cloud-user"
    if not requested_username and db.query(UserModel).filter(UserModel.username == username).first():
        username = f"{username[:54]}-{uuid.uuid4().hex[:8]}"

    new_user = UserModel(
        username=username,
        name=display_name,
        email=email,
        password_hash=hash_pw(user_data.password),
        role="Cloud Engineer"
    )
    db.add(new_user)
    db.commit()
    db.refresh(new_user)
    return {
        "message": "Workspace created",
        "token": create_session(db, new_user),
        "token_type": "bearer",
        "expires_in": int(SESSION_DURATION.total_seconds()),
        "user": new_user.to_dict(),
    }

@app.post("/api/auth/login")
def login(user_data: AuthRequest, db: Session = Depends(get_db)):
    identity = (user_data.email or user_data.username or "").strip()
    user = db.query(UserModel).filter(
        (UserModel.email == identity.lower()) | (UserModel.username == identity)
    ).first() if identity else None

    if not user or not verify_pw(user_data.password, user.password_hash):
        raise HTTPException(status_code=401, detail="Invalid username or password")

    if not user.password_hash.startswith("pbkdf2_sha256$"):
        user.password_hash = hash_pw(user_data.password)
        db.commit()

    return {
        "token": create_session(db, user),
        "token_type": "bearer",
        "expires_in": int(SESSION_DURATION.total_seconds()),
        "user": user.to_dict()
    }


@app.get("/api/auth/me")
def current_user_profile(current_user: UserModel = Depends(get_current_user)):
    return {"user": current_user.to_dict()}

@app.post("/api/auth/logout")
def logout(
    credentials: HTTPAuthorizationCredentials = Depends(auth_scheme),
    db: Session = Depends(get_db),
    current_user: UserModel = Depends(get_current_user),
):
    token_hash = hashlib.sha256(credentials.credentials.encode("utf-8")).hexdigest()
    session = db.query(UserSessionModel).filter(
        UserSessionModel.token_hash == token_hash,
        UserSessionModel.user_id == current_user.id,
    ).first()
    if session:
        db.delete(session)
        db.commit()
    return {"message": "Signed out"}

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

@app.post("/tasks/submit")
@app.post("/api/tasks/submit")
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
        os.makedirs("storage/uploads", exist_ok=True)
        input_file_path = f"storage/uploads/{task_id}_link.txt"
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
        input_file_path = f"storage/uploads/{task_id}_{safe_filename}"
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


@app.post("/tasks/submit-batch")
@app.post("/api/tasks/submit-batch")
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

    os.makedirs("storage/uploads", exist_ok=True)
    try:
        for job in normalized_jobs:
            if job["task_type"] == "qr_generator":
                job["input_path"] = f"storage/uploads/{job['task_id']}_link.txt"
                Path(job["input_path"]).write_text(job["qr_content"], encoding="utf-8")
            if job.get("upload"):
                extension = Path(job["upload"].filename or "").suffix.lower()
                name = safe_upload_name(job["upload"].filename, extension)
                job["input_path"] = f"storage/uploads/{job['task_id']}_{name}"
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

@app.get("/tasks")
@app.get("/api/tasks")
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

@app.get("/tasks/{task_id}")
@app.get("/api/tasks/{task_id}")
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


@app.delete("/tasks/{task_id}")
@app.delete("/api/tasks/{task_id}")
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


@app.get("/tasks/{task_id}/artifact/{artifact_type}")
@app.get("/api/tasks/{task_id}/artifact/{artifact_type}")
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

    allowed_root = os.path.realpath(os.path.join("storage", "uploads" if artifact_type == "input" else "results"))
    resolved_path = os.path.realpath(artifact_path)
    try:
        within_storage = os.path.commonpath((allowed_root, resolved_path)) == allowed_root
    except ValueError:
        within_storage = False
    if not within_storage or not os.path.isfile(resolved_path):
        raise HTTPException(status_code=404, detail="Artifact not found")

    return FileResponse(resolved_path, filename=os.path.basename(resolved_path))
