from unittest.mock import patch

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from controller import execution_service, telemetry
from controller.database_migrations import initialize_database
from models.task import ResourceMetricModel, TaskModel


def test_worker_releases_database_connection_between_tcp_frames(tmp_path):
    engine = create_engine(
        f"sqlite:///{(tmp_path / 'worker.db').as_posix()}",
        pool_size=1,
        max_overflow=0,
        pool_timeout=0.25,
    )
    try:
        initialize_database(engine)
        session = sessionmaker(bind=engine)
        with session.begin() as db:
            db.add(TaskModel(
                task_id="tcp-session-test", task_type="qr_generator", algorithm="first_fit",
                assigned_node="node1", status="QUEUED",
            ))

        checkouts = []

        def fake_dispatch(_endpoint, _payload, ack, event):
            checkouts.append(engine.pool.checkedout())
            ack({})
            checkouts.append(engine.pool.checkedout())
            event({"type": "RESOURCE", "cpu_usage": 15.0})
            event({"type": "EVENT", "status": "RUNNING"})
            checkouts.append(engine.pool.checkedout())
            return {"status": "COMPLETED", "output_file": "storage/results/tcp-test.png"}

        with (
            patch.object(execution_service, "SessionLocal", session),
            patch.object(execution_service, "_dispatch_tcp", side_effect=fake_dispatch),
            patch.object(telemetry, "SessionLocal", session),
            patch.object(telemetry, "_last_sampled", {}),
        ):
            execution_service.ExecutionService.dispatch_to_node(
                "tcp://localhost:9001", "tcp-session-test", "qr_generator", None,
            )

        assert checkouts == [0, 0, 0]
        assert engine.pool.checkedout() == 0
        with session() as db:
            task = db.get(TaskModel, "tcp-session-test")
            assert task.status == "COMPLETED"
            assert task.output_file == "storage/results/tcp-test.png"
            assert db.query(ResourceMetricModel).one().cpu_usage == 15.0
    finally:
        engine.dispose()
