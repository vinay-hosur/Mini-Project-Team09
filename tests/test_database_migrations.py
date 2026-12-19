import datetime

from sqlalchemy import create_engine, inspect
from sqlalchemy.orm import Session

from controller.database_migrations import initialize_database
from controller.resource_manager import NODE_SPECS
from models.task import Base, TaskModel, UserModel, VirtualNodeModel


def test_legacy_database_upgrade_preserves_rows_and_is_repeatable(tmp_path):
    engine = create_engine(f"sqlite:///{(tmp_path / 'legacy.db').as_posix()}")
    completed = datetime.datetime(2026, 1, 2, 12)
    with engine.begin() as connection:
        Base.metadata.create_all(connection)
        connection.exec_driver_sql("DROP INDEX ix_tasks_output_expires_at")
        connection.exec_driver_sql("ALTER TABLE tasks DROP COLUMN output_expires_at")
        connection.exec_driver_sql("ALTER TABLE tasks DROP COLUMN local_policy")
        connection.exec_driver_sql("ALTER TABLE tasks DROP COLUMN time_quantum")
        connection.exec_driver_sql("ALTER TABLE tasks DROP COLUMN user_id")
        connection.exec_driver_sql("ALTER TABLE users DROP COLUMN name")
        connection.exec_driver_sql(
            "INSERT INTO users (id, username, email, password_hash) VALUES (1, ?, ?, ?)",
            ("legacy", "legacy@example.test", "fixture"),
        )
        connection.exec_driver_sql(
            "INSERT INTO tasks (task_id, task_type, algorithm, status, output_file, completion_time) "
            "VALUES (?, ?, ?, ?, ?, ?)",
            ("legacy-task", "qr_generator", "first_fit", "COMPLETED", "storage/results/legacy.png", completed.isoformat(sep=" ")),
        )

    initialize_database(engine)
    with Session(engine) as db:
        task = db.get(TaskModel, "legacy-task")
        assert task.local_policy == "FCFS"
        assert task.time_quantum == 2.0
        assert task.user_id is None
        assert task.output_expires_at == completed + datetime.timedelta(days=7)
        assert db.get(UserModel, 1).to_dict()["name"] == "legacy"
        assert {node.node_id for node in db.query(VirtualNodeModel)} == set(NODE_SPECS)

        task.output_expires_at += datetime.timedelta(days=1)
        db.commit()

    initialize_database(engine)
    with Session(engine) as db:
        assert db.get(TaskModel, "legacy-task").output_expires_at == completed + datetime.timedelta(days=8)
        assert db.query(VirtualNodeModel).count() == len(NODE_SPECS)
    assert "name" in {column["name"] for column in inspect(engine).get_columns("users")}
    engine.dispose()
