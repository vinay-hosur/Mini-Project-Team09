TASK_NODE_CAPABILITIES = {
    # Workloads currently exposed in the workspace.
    "data_preprocessing": ["node1", "node2", "node4", "node5"],
    "csv_json_converter": ["node1", "node2", "node4", "node5"],
    "image_optimizer": ["node1", "node2", "node4", "node5"],
    "pdf_brief": ["node2", "node3", "node4", "node5"],
    "file_integrity": ["node1", "node2", "node3", "node4", "node5"],
    "qr_generator": ["node1", "node2", "node3", "node4", "node5"],
}


def get_schedulable_nodes(
    task_type: str,
    available_nodes: dict,
    required_cpu_cores: float = 0.0,
    required_ram_mb: int = 0,
    local_policy: str | None = None,
) -> list[str]:
    allowed_nodes = TASK_NODE_CAPABILITIES.get(task_type, list(available_nodes.keys()))
    online_nodes = [
        node_id for node_id in allowed_nodes
        if available_nodes.get(node_id, {}).get("status") == "Online"
        and float(available_nodes[node_id].get(
            "free_cpu_cores",
            float(available_nodes[node_id].get("cpu_cores", 0.0))
            * max(0.0, 1.0 - float(available_nodes[node_id].get("cpu_usage", 0.0)) / 100.0),
        )) >= required_cpu_cores
        and int(available_nodes[node_id].get(
            "available_ram_mb",
            float(available_nodes[node_id].get("total_ram_gb", 0.0)) * 1024,
        )) >= required_ram_mb
        and _supports_local_policy(available_nodes[node_id], local_policy)
    ]
    primary_nodes = [
        node_id for node_id in online_nodes
        if available_nodes[node_id].get("role", "Primary") != "Backup"
    ]
    backup_nodes = [
        node_id for node_id in online_nodes
        if available_nodes[node_id].get("role") == "Backup"
    ]
    if primary_nodes:
        return primary_nodes
    if backup_nodes:
        return backup_nodes
    return online_nodes


def _supports_local_policy(node: dict, local_policy: str | None) -> bool:
    if not local_policy:
        return True

    active_policies = set(node.get("active_local_policies", []))
    if node.get("scheduling_conflict") or len(active_policies) > 1:
        return False
    if active_policies and active_policies != {local_policy}:
        return False

    has_live_work = (
        int(node.get("queue_length", 0)) > 0
        or int(node.get("active_jobs", 0)) > 0
        or bool(active_policies)
    )
    current_policy = node.get("batch_policy") or next(iter(active_policies), node.get("scheduling_policy", "FCFS"))
    return not has_live_work or current_policy == local_policy


def reserve_capacity(node: dict, required_cpu_cores: float, required_ram_mb: int) -> None:
    """Reserve this batch's planned task resources in the scheduler's local copy."""
    node.setdefault(
        "free_cpu_cores",
        float(node.get("cpu_cores", 0.0)) * max(0.0, 1.0 - float(node.get("cpu_usage", 0.0)) / 100.0),
    )
    node["free_cpu_cores"] = max(0.0, float(node["free_cpu_cores"]) - required_cpu_cores)
    total_ram = int(node.get("available_ram_mb", float(node.get("total_ram_gb", 0.0)) * 1024))
    node["available_ram_mb"] = max(0, total_ram - required_ram_mb)
