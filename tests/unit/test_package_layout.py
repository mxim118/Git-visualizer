import importlib
import struct
import tomllib
from pathlib import Path

import pytest

from git_visualizer import __version__

PACKAGES = [
    "git_visualizer",
    "git_visualizer.domain",
    "git_visualizer.domain.models",
    "git_visualizer.application",
    "git_visualizer.application.services",
    "git_visualizer.infrastructure",
    "git_visualizer.infrastructure.git",
    "git_visualizer.presentation",
    "git_visualizer.presentation.windows",
    "git_visualizer.presentation.widgets",
    "git_visualizer.presentation.dialogs",
    "git_visualizer.presentation.controllers",
    "git_visualizer.presentation.workers",
]


@pytest.mark.parametrize("package", PACKAGES)
def test_package_is_importable(package: str) -> None:
    importlib.import_module(package)


def test_application_version_matches_pyproject() -> None:
    """Версия для UI и версия пакета не должны расходиться."""
    pyproject = Path(__file__).resolve().parents[2] / "pyproject.toml"
    with pyproject.open("rb") as file:
        project = tomllib.load(file)["project"]

    assert project["version"] == __version__


def test_packaged_application_icon(qt_app) -> None:
    from PySide6.QtGui import QIcon
    import git_visualizer

    icon_path = Path(git_visualizer.__file__).parent / "assets" / "GitVisualizer.ico"
    raw = icon_path.read_bytes()
    assert struct.unpack_from("<HHH", raw) == (0, 1, 7)
    entries = [
        struct.unpack_from("<BBBBHHII", raw, 6 + i * 16)
        for i in range(7)
    ]
    assert [(w or 256, h or 256) for w, h, *_ in entries] == [
        (size, size) for size in (16, 24, 32, 48, 64, 128, 256)
    ]
    assert all(offset + length <= len(raw) for *_, length, offset in entries)
    icon = QIcon(str(icon_path))
    assert not icon.isNull()
    assert not icon.pixmap(32, 32).isNull()
