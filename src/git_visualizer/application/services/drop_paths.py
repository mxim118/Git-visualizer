"""Filesystem-only validation of directory paths received by drag and drop."""
from git_visualizer.localization import tr
from pathlib import Path
import os
import stat


class DroppedPathError(ValueError):
    """A stable, user-safe reason for rejecting a dropped path."""


NETWORK = "сетевой путь"
INVALID = "некорректный локальный путь"
MISSING = "каталог не найден или недоступен"
FILE = "не каталог"


def _local(path: Path) -> bool:
    if str(path).replace("\\", "/").startswith("//"):
        return False
    if os.name == "nt" and path.drive:
        # Mapped SMB drives are not local directories either.
        import ctypes
        if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) == 4:
            return False
    return True


def validate_dropped_directory(raw: str) -> Path:
    """Never pass a file, relative path or network directory to Git discovery."""
    try:
        path = Path(raw)
        if not raw or "\0" in raw or not path.is_absolute():
            raise DroppedPathError(tr(INVALID))
        if not _local(path):
            raise DroppedPathError(tr(NETWORK))
        canonical = path.resolve(strict=True)
        if not _local(canonical):
            raise DroppedPathError(tr(NETWORK))
        if not stat.S_ISDIR(canonical.stat().st_mode):
            raise DroppedPathError(tr(FILE))
    except DroppedPathError:
        raise
    except (OSError, RuntimeError, ValueError):
        raise DroppedPathError(tr(MISSING)) from None
    return canonical
