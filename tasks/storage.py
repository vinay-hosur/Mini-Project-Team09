from pathlib import Path


STORAGE_DIR = Path("storage")
UPLOADS_DIR = STORAGE_DIR / "uploads"
RESULTS_DIR = STORAGE_DIR / "results"
PROCESSING_DIR = STORAGE_DIR / "processing"


def ensure_storage_directories() -> None:
    for directory in (UPLOADS_DIR, RESULTS_DIR, PROCESSING_DIR):
        directory.mkdir(parents=True, exist_ok=True)


def resolve_artifact(path: str, *directories: Path) -> Path | None:
    """Resolve stored relative or absolute paths within the configured artifact directories."""
    try:
        resolved = Path(path).resolve()
        root = STORAGE_DIR.resolve()
        if any(resolved.is_relative_to(root / directory.name) for directory in directories):
            return resolved
    except (OSError, RuntimeError, ValueError):
        pass
    return None
