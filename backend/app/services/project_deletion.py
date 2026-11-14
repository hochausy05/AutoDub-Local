"""Safe deletion of a Project's server-managed media directory."""

from __future__ import annotations

import shutil
import stat
from pathlib import Path
from uuid import UUID

from app.core.config import get_storage_root


class ProjectStoragePathError(RuntimeError):
    """The canonical Project media directory is unsafe or cannot be removed."""


def _is_link_or_junction(path: Path) -> bool:
    """Detect symlinks and Windows reparse-point junctions before recursive cleanup."""
    if path.is_symlink():
        return True
    is_junction = getattr(path, "is_junction", None)
    if callable(is_junction) and is_junction():
        return True
    try:
        attributes = path.lstat().st_file_attributes
    except (AttributeError, FileNotFoundError):
        return False
    return bool(attributes & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0x400))


def project_storage_directory(project_id: UUID) -> Path:
    """Resolve exactly storage/projects/<project UUID>, rejecting symlink paths."""
    storage_root = get_storage_root().resolve()
    projects_root = storage_root / "projects"
    project_directory = projects_root / str(project_id)

    try:
        if _is_link_or_junction(projects_root) or _is_link_or_junction(project_directory):
            raise ProjectStoragePathError("Project media path contains a symbolic link.")
        if project_directory.exists() and not project_directory.is_dir():
            raise ProjectStoragePathError("Project media path is not a directory.")

        resolved_directory = project_directory.resolve(strict=False)
        if resolved_directory != project_directory or not resolved_directory.is_relative_to(storage_root):
            raise ProjectStoragePathError("Project media path escapes server storage.")

        if project_directory.exists():
            for path in project_directory.rglob("*"):
                if _is_link_or_junction(path):
                    raise ProjectStoragePathError("Project media contains a symbolic link.")
        return project_directory
    except OSError as error:
        raise ProjectStoragePathError("Unable to validate the Project media directory.") from error


def remove_project_storage(project_id: UUID) -> None:
    """Remove only the canonical Project UUID directory after its DB row is committed deleted."""
    project_directory = project_storage_directory(project_id)
    if not project_directory.exists():
        return
    try:
        shutil.rmtree(project_directory)
    except OSError as error:
        raise ProjectStoragePathError("Unable to remove Project media files.") from error
