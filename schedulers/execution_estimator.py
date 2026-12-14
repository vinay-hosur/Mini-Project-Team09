import os

def estimate_execution_time(
    task_type: str,
    input_file: str | None,
    node_info: dict,
    input_size_bytes: int | None = None,
) -> float:
    """
    Estimates execution time based on file size, task complexity factor, and node CPU capacity.
    """
    file_size_mb = 1.0
    if input_file and os.path.exists(input_file):
        try:
            file_size_mb = os.path.getsize(input_file) / (1024 * 1024)
        except Exception:
            file_size_mb = 1.0
    elif input_size_bytes is not None and input_size_bytes > 0:
        file_size_mb = input_size_bytes / (1024 * 1024)

    # Base complexity weights per task type
    weights = {
        "data_preprocessing": 1.1,
        "image_optimizer": 2.5,
        "pdf_brief": 2.4,
        "file_integrity": 0.6,
        "qr_generator": 0.5,
        "csv_json_converter": 1.2,
    }
    
    base_weight = weights.get(task_type, 2.0)
    cpu_cores = float(node_info.get("cpu_cores", 2.0))
    current_load = float(node_info.get("cpu_usage", 0.0)) / 100.0  # Load ratio 0 to 1

    load_multiplier = 1.0 + current_load
    estimated_time = (file_size_mb * base_weight * load_multiplier) / max(cpu_cores, 1.0)
    
    return round(max(estimated_time, 0.1), 3)
