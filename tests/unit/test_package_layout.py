import importlib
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
