from schedulers.capabilities import get_schedulable_nodes

def select_node_first_fit(
    task_type: str,
    input_file: str,
    available_nodes: dict,
    required_cpu_cores: float = 0.0,
    required_ram_mb: int = 0,
    local_policy: str | None = None,
) -> str:
    """
    Selects the first node capable of running the task that is Online.
    """
    schedulable_nodes = get_schedulable_nodes(
        task_type, available_nodes, required_cpu_cores, required_ram_mb, local_policy
    )
    if schedulable_nodes:
        return schedulable_nodes[0]
    raise RuntimeError("No online worker can run this workload")
