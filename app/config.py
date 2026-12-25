"""Application filesystem paths and runtime configuration."""

from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class AppPaths:
    """Resolved directories and file paths used by the application."""

    base_dir: Path
    template_path: Path
    data_dir: Path
    db_path: Path
    uploads_dir: Path
    output_excel_dir: Path
    static_dir: Path


def resolve_app_paths(base_dir: Path) -> AppPaths:
    """Build and verify application paths anchored at base_dir."""
    resolved_base = base_dir.resolve()
    data_dir = resolved_base / "data"
    return AppPaths(
        base_dir=resolved_base,
        template_path=resolved_base / "templates" / "MauNhapDanhMucSanPham.xlsx",
        data_dir=data_dir,
        db_path=data_dir / "medcomm.db",
        uploads_dir=data_dir / "uploads",
        output_excel_dir=resolved_base / "output_excel",
        static_dir=resolved_base / "static",
    )


def ensure_runtime_directories(paths: AppPaths) -> None:
    """Create mutable runtime directories if they do not exist."""
    paths.data_dir.mkdir(parents=True, exist_ok=True)
    paths.uploads_dir.mkdir(parents=True, exist_ok=True)
    paths.output_excel_dir.mkdir(parents=True, exist_ok=True)
