from sqlalchemy import Column, String, Float, DateTime, Text, Integer, ForeignKey
from sqlalchemy.orm import declarative_base
import datetime

Base = declarative_base()

class UserModel(Base):
    __tablename__ = "users"

    id = Column(Integer, primary_key=True, autoincrement=True)
    username = Column(String(64), unique=True, index=True, nullable=False)
    name = Column(String(100), nullable=True)
    email = Column(String(128), unique=True, index=True, nullable=False)
    password_hash = Column(String(128), nullable=False)
    role = Column(String(32), default="Engineer")
    created_at = Column(DateTime, default=datetime.datetime.utcnow)

    def to_dict(self):
        return {
            "id": self.id,
            "username": self.username,
            "name": self.name or self.username,
            "email": self.email,
            "role": self.role,
            "created_at": self.created_at.isoformat() if self.created_at else None
        }

class TaskModel(Base):
    __tablename__ = "tasks"

    task_id = Column(String(64), primary_key=True, index=True)
    task_type = Column(String(64), nullable=False)
    algorithm = Column(String(64), nullable=False)
    local_policy = Column(String(16), nullable=False, default="FCFS")
    time_quantum = Column(Float, nullable=False, default=2.0)
    status = Column(String(32), default="SUBMITTED")
    assigned_node = Column(String(32), nullable=True)
    queue_position = Column(Integer, nullable=True)
    estimated_execution_time = Column(Float, default=0.0)
    input_size_bytes = Column(Integer, default=0)
    required_cpu_cores = Column(Float, default=0.0)
    required_ram_mb = Column(Integer, default=0)
    user_id = Column(String(64), nullable=True)
    
    input_file = Column(String(255), nullable=True)
    output_file = Column(String(255), nullable=True)

    submission_time = Column(DateTime, default=datetime.datetime.utcnow)
    scheduling_time = Column(DateTime, nullable=True)
    start_time = Column(DateTime, nullable=True)
    completion_time = Column(DateTime, nullable=True)
    output_expires_at = Column(DateTime, nullable=True, index=True)

    waiting_time = Column(Float, default=0.0)
    execution_time = Column(Float, default=0.0)
    turnaround_time = Column(Float, default=0.0)
    avg_cpu = Column(Float, default=0.0)
    peak_cpu = Column(Float, default=0.0)
    avg_ram = Column(Float, default=0.0)
    peak_ram = Column(Float, default=0.0)
    
    error_message = Column(Text, nullable=True)

    def to_dict(self):
        return {
            "task_id": self.task_id,
            "task_type": self.task_type,
            "algorithm": self.algorithm,
            "local_policy": self.local_policy,
            "time_quantum": self.time_quantum,
            "status": self.status,
            "assigned_node": self.assigned_node,
            "queue_position": self.queue_position,
            "estimated_execution_time": self.estimated_execution_time,
            "input_size_bytes": self.input_size_bytes,
            "required_cpu_cores": self.required_cpu_cores,
            "required_ram_mb": self.required_ram_mb,
            "input_file": self.input_file,
            "output_file": self.output_file if not self.result_expired else None,
            "output_expires_at": self.output_expires_at.isoformat() if self.output_expires_at else None,
            "result_available": bool(self.output_file and not self.result_expired),
            "result_expired": self.result_expired,
            "submission_time": self.submission_time.isoformat() if self.submission_time else None,
            "scheduling_time": self.scheduling_time.isoformat() if self.scheduling_time else None,
            "start_time": self.start_time.isoformat() if self.start_time else None,
            "completion_time": self.completion_time.isoformat() if self.completion_time else None,
            "waiting_time": self.waiting_time,
            "execution_time": self.execution_time,
            "turnaround_time": self.turnaround_time,
            "avg_cpu": self.avg_cpu,
            "peak_cpu": self.peak_cpu,
            "avg_ram": self.avg_ram,
            "peak_ram": self.peak_ram,
            "error_message": self.error_message
        }

    @property
    def result_expired(self):
        return bool(
            self.status == "COMPLETED"
            and self.output_expires_at
            and self.output_expires_at <= datetime.datetime.utcnow()
        )


class UserSessionModel(Base):
    __tablename__ = "cloudcluster_auth_sessions"

    token_hash = Column(String(64), primary_key=True)
    user_id = Column(Integer, ForeignKey("users.id"), nullable=False, index=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)
    expires_at = Column(DateTime, nullable=False, index=True)


class VirtualNodeModel(Base):
    __tablename__ = "virtual_nodes"

    node_id = Column(String(32), primary_key=True)
    role = Column(String(16), nullable=False, default="Primary")
    cpu_cores = Column(Float, nullable=False, default=2.0)
    total_ram_gb = Column(Float, nullable=False, default=4.0)
    status = Column(String(16), nullable=False, default="Offline")
    scheduling_policy = Column(String(16), nullable=False, default="FCFS")
    updated_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)


class AllocationModel(Base):
    __tablename__ = "allocations"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(64), ForeignKey("tasks.task_id"), nullable=False, index=True)
    node_id = Column(String(32), ForeignKey("virtual_nodes.node_id"), nullable=False)
    algorithm = Column(String(16), nullable=False)
    estimated_execution_time = Column(Float, nullable=False)
    queue_position = Column(Integer, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)


class TaskExecutionModel(Base):
    __tablename__ = "task_executions"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(64), ForeignKey("tasks.task_id"), nullable=False, index=True)
    status = Column(String(32), nullable=False)
    started_at = Column(DateTime, nullable=True)
    finished_at = Column(DateTime, nullable=True)
    duration = Column(Float, default=0.0)
    output_file = Column(String(255), nullable=True)
    error_message = Column(Text, nullable=True)
    avg_cpu = Column(Float, default=0.0)
    peak_cpu = Column(Float, default=0.0)
    avg_ram = Column(Float, default=0.0)
    peak_ram = Column(Float, default=0.0)
    gantt_intervals = Column(Text, nullable=True)


class ScheduleLogModel(Base):
    __tablename__ = "schedule_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    batch_id = Column(String(64), nullable=False, index=True)
    algorithm = Column(String(16), nullable=False)
    task_count = Column(Integer, nullable=False)
    assignments_json = Column(Text, nullable=False)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)


class TaskLogModel(Base):
    __tablename__ = "task_logs"

    id = Column(Integer, primary_key=True, autoincrement=True)
    task_id = Column(String(64), ForeignKey("tasks.task_id"), nullable=False, index=True)
    status = Column(String(32), nullable=False)
    message = Column(Text, nullable=True)
    created_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False)


class ResourceMetricModel(Base):
    __tablename__ = "resource_metrics"

    id = Column(Integer, primary_key=True, autoincrement=True)
    node_id = Column(String(32), ForeignKey("virtual_nodes.node_id"), nullable=False, index=True)
    sampled_at = Column(DateTime, default=datetime.datetime.utcnow, nullable=False, index=True)
    cpu_usage = Column(Float, nullable=False, default=0.0)
    ram_usage = Column(Float, nullable=False, default=0.0)
    available_ram_mb = Column(Integer, nullable=False, default=0)
    queue_length = Column(Integer, nullable=False, default=0)
    active_jobs = Column(Integer, nullable=False, default=0)
