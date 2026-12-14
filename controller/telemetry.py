from datetime import datetime, timedelta
import logging
import threading

from controller.database import SessionLocal
from controller.resource_manager import NODE_SPECS
from models.task import ResourceMetricModel, VirtualNodeModel


logger = logging.getLogger(__name__)
_last_sampled: dict[str, datetime] = {}
_sample_lock = threading.Lock()
SAMPLE_INTERVAL = timedelta(seconds=2)


def record_resource_feedback(node_id: str, metrics: dict) -> None:
    """Persist worker telemetry through E4 while keeping samples at a useful rate."""
    now = datetime.utcnow()
    with _sample_lock:
        previous = _last_sampled.get(node_id)
        if previous and now - previous < SAMPLE_INTERVAL:
            return
        _last_sampled[node_id] = now

    specs = NODE_SPECS.get(node_id)
    if not specs:
        return
    db = SessionLocal()
    try:
        node = db.query(VirtualNodeModel).filter(VirtualNodeModel.node_id == node_id).first()
        if not node:
            node = VirtualNodeModel(node_id=node_id)
            db.add(node)
        node.role = specs.get("role", "Primary")
        node.cpu_cores = float(specs["cpu_cores"])
        node.total_ram_gb = float(specs["total_ram_gb"])
        node.status = metrics.get("status", "Online")
        node.scheduling_policy = metrics.get("scheduling_policy", node.scheduling_policy or "FCFS")
        node.updated_at = now
        db.add(ResourceMetricModel(
            node_id=node_id,
            sampled_at=now,
            cpu_usage=float(metrics.get("cpu_usage", 0.0)),
            ram_usage=float(metrics.get("ram_usage", 0.0)),
            available_ram_mb=int(metrics.get("available_ram_mb", 0)),
            queue_length=int(metrics.get("queue_length", 0)),
            active_jobs=int(metrics.get("active_jobs", 0)),
        ))
        db.commit()
    except Exception:
        db.rollback()
        logger.exception("Could not persist resource feedback for %s", node_id)
    finally:
        db.close()


def record_cluster_snapshot(resources: dict) -> None:
    for node_id, metrics in resources.items():
        record_resource_feedback(node_id, metrics)
