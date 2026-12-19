import datetime

from sqlalchemy import inspect, text
from sqlalchemy.engine import Engine
from sqlalchemy.orm import Session

from controller.resource_manager import NODE_SPECS
from controller.task_manager import RESULT_RETENTION
from models.task import Base, TaskModel, VirtualNodeModel


LEGACY_COLUMNS = {
    "tasks": {
        "user_id": "VARCHAR(64)",
        "queue_position": "INTEGER",
        "local_policy": "VARCHAR(16) NOT NULL DEFAULT 'FCFS'",
        "time_quantum": "FLOAT NOT NULL DEFAULT 2.0",
        "estimated_execution_time": "FLOAT DEFAULT 0.0",
        "input_size_bytes": "INTEGER DEFAULT 0",
        "required_cpu_cores": "FLOAT DEFAULT 0.0",
        "required_ram_mb": "INTEGER DEFAULT 0",
        "turnaround_time": "FLOAT DEFAULT 0.0",
        "output_expires_at": "DATETIME",
    },
    "users": {"name": "VARCHAR(100)"},
}


def initialize_database(engine: Engine) -> None:
    """Create the schema and apply supported legacy upgrades at startup."""
    with engine.begin() as connection:
        # Serialize SQLite startup writers and make schema changes rollback with data changes.
        if connection.dialect.name == "sqlite":
            connection.exec_driver_sql("BEGIN IMMEDIATE")

        Base.metadata.create_all(bind=connection)
        schema = inspect(connection)
        for table, additions in LEGACY_COLUMNS.items():
            columns = {column["name"] for column in schema.get_columns(table)}
            for column, sql_type in additions.items():
                if column not in columns:
                    connection.execute(text(f"ALTER TABLE {table} ADD COLUMN {column} {sql_type}"))

        with Session(bind=connection) as db:
            legacy_results = db.query(TaskModel).filter(
                TaskModel.status == "COMPLETED",
                TaskModel.output_file.isnot(None),
                TaskModel.output_expires_at.is_(None),
            )
            for task in legacy_results:
                finished_at = task.completion_time or task.submission_time or datetime.datetime.utcnow()
                task.output_expires_at = finished_at + RESULT_RETENTION

            existing_nodes = {node_id for (node_id,) in db.query(VirtualNodeModel.node_id)}
            for node_id, specs in NODE_SPECS.items():
                if node_id not in existing_nodes:
                    db.add(VirtualNodeModel(
                        node_id=node_id,
                        role=specs.get("role", "Primary"),
                        cpu_cores=specs["cpu_cores"],
                        total_ram_gb=specs["total_ram_gb"],
                        status="Offline",
                        scheduling_policy="FCFS",
                    ))
            db.flush()
