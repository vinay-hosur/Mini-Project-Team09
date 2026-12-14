from schedulers.execution_estimator import estimate_execution_time
from schedulers.capabilities import reserve_capacity
from schedulers.first_fit import select_node_first_fit
from schedulers.min_min import select_node_min_min
from schedulers.max_min import select_node_max_min
from pathlib import Path

ALLOCATION_ALGORITHMS = {"first_fit", "min_min", "max_min"}

class SchedulerService:
    @staticmethod
    def _algorithm_for(task_type: str, input_file: str) -> str:
        try:
            file_size_mb = Path(input_file).stat().st_size / (1024 * 1024) if input_file else 0.0
        except OSError:
            file_size_mb = 0.0
        if task_type in {"qr_generator", "data_preprocessing"} or (task_type != "pdf_brief" and file_size_mb < 0.2):
            return "first_fit"
        if task_type == "pdf_brief" or file_size_mb > 2.0:
            return "max_min"
        return "min_min"

    @staticmethod
    def schedule_batch(tasks_queue: list, available_nodes: dict, existing_jobs: list | None = None) -> dict:
        """Schedule a mixed batch with shared virtual worker queues.

        Each task uses its requested allocation algorithm. Queue positions and
        resource reservations include jobs already waiting on each worker.
        """
        online_nodes = [node for node, details in available_nodes.items() if details.get("status") == "Online"]
        if not online_nodes:
            raise RuntimeError("No online worker nodes are available for this workload")

        available_nodes = {node_id: dict(details) for node_id, details in available_nodes.items()}

        active_statuses = {"SUBMITTED", "QUEUED", "READY", "RUNNING", "PAUSED"}
        policies_by_node = {}
        for existing in existing_jobs or []:
            node_id = getattr(existing, "assigned_node", None) if not isinstance(existing, dict) else existing.get("assigned_node")
            status = getattr(existing, "status", "QUEUED") if not isinstance(existing, dict) else existing.get("status", "QUEUED")
            policy = getattr(existing, "local_policy", "FCFS") if not isinstance(existing, dict) else existing.get("local_policy", "FCFS")
            if node_id in available_nodes and status in active_statuses:
                policies_by_node.setdefault(node_id, set()).add(policy or "FCFS")
        for node_id, policies in policies_by_node.items():
            available_nodes[node_id]["active_local_policies"] = sorted(policies)
            if len(policies) > 1:
                available_nodes[node_id]["scheduling_conflict"] = True

        grouped = {"max_min": [], "min_min": [], "first_fit": []}
        for task in tasks_queue:
            selected = task.get("allocation_algorithm") or task.get("algorithm") or "auto"
            algorithm = (
                SchedulerService._algorithm_for(task.get("task_type", ""), task.get("input_file", ""))
                if selected == "auto"
                else selected
            )
            if algorithm not in ALLOCATION_ALGORITHMS:
                raise ValueError("Choose First Fit, Min-Min, Max-Min, or automatic allocation")
            task["algorithm"] = algorithm
            task.setdefault("local_policy", "FCFS")
            task.setdefault("time_quantum", 2.0)
            grouped[algorithm].append(task)

        tracked_counts = {node_id: 0 for node_id in available_nodes}
        for existing in existing_jobs or []:
            node_id = getattr(existing, "assigned_node", None) if not isinstance(existing, dict) else existing.get("assigned_node")
            if node_id in tracked_counts:
                tracked_counts[node_id] += 1

        # Account for measured queue pressure not represented by E4 task rows
        # (for example, work accepted by a worker before a recent DB snapshot).
        reserved = {}
        positions = {}
        for node_id, info in available_nodes.items():
            observed_jobs = max(0, int(info.get("queue_length", 0))) + max(0, int(info.get("active_jobs", 0)))
            untracked_jobs = max(0, observed_jobs - tracked_counts[node_id])
            load_seconds = max(float(info.get("cpu_usage", 0.0)), float(info.get("ram_usage", 0.0))) / 100.0 * 2.0
            reserved[node_id] = load_seconds + untracked_jobs
            positions[node_id] = max(tracked_counts[node_id], observed_jobs)

        for existing in existing_jobs or []:
            node_id = getattr(existing, "assigned_node", None) if not isinstance(existing, dict) else existing.get("assigned_node")
            if node_id not in reserved:
                continue
            task_type = getattr(existing, "task_type", None) if not isinstance(existing, dict) else existing.get("task_type")
            input_file = getattr(existing, "input_file", None) if not isinstance(existing, dict) else existing.get("input_file")
            input_size_bytes = getattr(existing, "input_size_bytes", None) if not isinstance(existing, dict) else existing.get("input_size_bytes")
            status = getattr(existing, "status", "QUEUED") if not isinstance(existing, dict) else existing.get("status", "QUEUED")
            duration = estimate_execution_time(task_type, input_file, available_nodes[node_id], input_size_bytes)
            reserved[node_id] += duration * (0.45 if status == "RUNNING" else 1.0)
            required_cpu = getattr(existing, "required_cpu_cores", 0.0) if not isinstance(existing, dict) else existing.get("required_cpu_cores", 0.0)
            required_ram = getattr(existing, "required_ram_mb", 0) if not isinstance(existing, dict) else existing.get("required_ram_mb", 0)
            reserve_capacity(available_nodes[node_id], float(required_cpu or 0.0), int(required_ram or 0))
        assignment_order = []
        for algorithm, selector in (("max_min", select_node_max_min), ("min_min", select_node_min_min)):
            selected = selector(grouped[algorithm], available_nodes, reserved) if grouped[algorithm] else {}
            by_id = {task["task_id"]: task for task in grouped[algorithm]}
            for task_id, node_id in selected.items():
                task = by_id[task_id]
                duration = estimate_execution_time(task["task_type"], task.get("input_file"), available_nodes[node_id], task.get("input_size_bytes"))
                reserved[node_id] = reserved.get(node_id, 0.0) + duration
                assignment_order.append((task, node_id))

        for task in grouped["first_fit"]:
            node_id = select_node_first_fit(
                task["task_type"], task.get("input_file", ""), available_nodes,
                float(task.get("required_cpu_cores", 0.0)),
                int(task.get("required_ram_mb", 0)),
                task.get("local_policy"),
            )
            duration = estimate_execution_time(task["task_type"], task.get("input_file"), available_nodes[node_id], task.get("input_size_bytes"))
            reserved[node_id] = reserved.get(node_id, 0.0) + duration
            reserve_capacity(
                available_nodes[node_id],
                float(task.get("required_cpu_cores", 0.0)),
                int(task.get("required_ram_mb", 0)),
            )
            if task.get("local_policy"):
                available_nodes[node_id]["batch_policy"] = task["local_policy"]
            assignment_order.append((task, node_id))

        assignments = {}
        for task, node_id in assignment_order:
            positions[node_id] = positions.get(node_id, 0) + 1
            assignments[task["task_id"]] = {
                "algorithm": task["algorithm"],
                "assigned_node": node_id,
                "queue_position": positions[node_id],
                "local_policy": task.get("local_policy", "FCFS"),
                "time_quantum": float(task.get("time_quantum", 2.0)),
                "estimated_execution_time": round(
                    estimate_execution_time(task["task_type"], task.get("input_file"), available_nodes[node_id], task.get("input_size_bytes")), 3
                ),
            }
        return assignments

    @staticmethod
    def auto_select_algorithm(task_type: str, input_file: str, available_nodes: dict) -> tuple[str, str]:
        """
        Intelligently decides which DAA algorithm to deploy based on workload characteristics:
        - Quick tasks (QR generation and CSV preprocessing) -> 'first_fit'
        - Moderate tasks or small images/charts (< 2MB) -> 'min_min' (Prioritizes shortest completion times)
        - PDF briefs and larger uploads -> 'max_min'
        
        Returns: (algorithm_name, selected_node_id)
        """
        assignment = SchedulerService.schedule_batch(
            [{"task_id": "auto_eval", "task_type": task_type, "input_file": input_file}],
            available_nodes,
        )["auto_eval"]
        return assignment["algorithm"], assignment["assigned_node"]
