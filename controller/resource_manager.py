import logging
import os
import json
import socket
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlparse


logger = logging.getLogger(__name__)

NODE_SPECS = {
    "node1": {"cpu_cores": 2.0, "total_ram_gb": 4},
    "node2": {"cpu_cores": 4.0, "total_ram_gb": 8},
    "node3": {"cpu_cores": 8.0, "total_ram_gb": 16},
    "node4": {"cpu_cores": 2.0, "total_ram_gb": 4, "role": "Backup"},
    "node5": {"cpu_cores": 2.0, "total_ram_gb": 4, "role": "Backup"}
}


class ResourceManager:
    def __init__(self):
        self.nodes = {
            "node1": os.getenv("NODE1_URL", "http://localhost:8001"),
            "node2": os.getenv("NODE2_URL", "http://localhost:8002"),
            "node3": os.getenv("NODE3_URL", "http://localhost:8003"),
            "node4": os.getenv("NODE4_URL", "http://localhost:8004"),
            "node5": os.getenv("NODE5_URL", "http://localhost:8005")
        }
        self.tcp_nodes = {
            "node1": os.getenv("NODE1_TCP_URL", "tcp://localhost:9001"),
            "node2": os.getenv("NODE2_TCP_URL", "tcp://localhost:9002"),
            "node3": os.getenv("NODE3_TCP_URL", "tcp://localhost:9003"),
            "node4": os.getenv("NODE4_TCP_URL", "tcp://localhost:9004"),
            "node5": os.getenv("NODE5_TCP_URL", "tcp://localhost:9005"),
        }
        self._health_executor = ThreadPoolExecutor(
            max_workers=len(self.nodes),
            thread_name_prefix="worker-health"
        )

    def get_cluster_resources(self) -> dict:
        """
        Polls all workers; reachable backups stay scheduling-offline until failover.
        """
        node_results = self._health_executor.map(self._get_node_resources, self.tcp_nodes.items())
        resources = dict(node_results)
        primary_failure = any(
            specs.get("role", "Primary") == "Primary"
            and resources[node_id]["health_status"] != "Online"
            for node_id, specs in NODE_SPECS.items()
        )

        for node_id, specs in NODE_SPECS.items():
            if specs.get("role") == "Backup":
                is_reachable = resources[node_id]["health_status"] == "Online"
                resources[node_id]["status"] = (
                    "Online" if is_reachable and primary_failure else "Offline"
                )
                resources[node_id]["standby"] = is_reachable and not primary_failure

        return resources

    @staticmethod
    def _get_node_resources(node_entry: tuple[str, str]) -> tuple[str, dict]:
        node_id, endpoint = node_entry
        specs = NODE_SPECS[node_id]

        try:
            parsed = urlparse(endpoint)
            if parsed.scheme != "tcp" or not parsed.hostname or not parsed.port:
                raise ValueError(f"Invalid TCP endpoint: {endpoint}")
            with socket.create_connection((parsed.hostname, parsed.port), timeout=0.8) as connection:
                connection.settimeout(0.8)
                connection.sendall(b'{"type":"HEALTH"}\n')
                data = json.loads(connection.makefile("rb").readline(1024 * 1024 + 1))
            if data.get("type") != "HEALTH":
                raise ValueError("Worker returned an invalid health message")
            return node_id, {
                "status": "Online",
                "health_status": "Online",
                "cpu_usage": data["cpu_usage"],
                "ram_usage": data["ram_usage"],
                "available_ram_mb": data["available_ram_mb"],
                "queue_length": int(data.get("queue_length", 0)),
                "active_jobs": int(data.get("active_jobs", 0)),
                "scheduling_policy": data.get("scheduling_policy", "FCFS"),
                "supported_tasks": data.get("supported_tasks", []),
                "cpu_cores": specs["cpu_cores"],
                "total_ram_gb": specs["total_ram_gb"],
                "role": specs.get("role", "Primary")
            }
        except (OSError, ValueError, KeyError, TypeError) as error:
            logger.warning("Worker %s TCP health check failed at %s: %s", node_id, endpoint, error)
            return node_id, {
                "status": "Offline",
                "health_status": "Offline",
                "cpu_usage": 0.0,
                "ram_usage": 0.0,
                "available_ram_mb": 0,
                "cpu_cores": specs["cpu_cores"],
                "total_ram_gb": specs["total_ram_gb"],
                "role": specs.get("role", "Primary")
            }
