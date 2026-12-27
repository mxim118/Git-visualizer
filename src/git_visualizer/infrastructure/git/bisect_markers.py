"""Native worktree-local Bisect metadata; empty refs/bisect after reset is normal."""
from pathlib import Path

from git_visualizer.infrastructure.git.rebase_state import present

BISECT_FILES = (
    "BISECT_START", "BISECT_LOG", "BISECT_TERMS", "BISECT_NAMES",
    "BISECT_EXPECTED_REV", "BISECT_HEAD", "BISECT_ANCESTORS_OK",
    "BISECT_RUN", "BISECT_FIRST_PARENT",
)
BISECT_REFS = "refs/bisect"
BISECT_MARKERS = frozenset((*BISECT_FILES, BISECT_REFS))


def marker_paths(git_dir: Path) -> dict[str, Path]:
    return {name: git_dir / name for name in BISECT_MARKERS}


def marker_present(name: str, path: Path) -> bool:
    if name == BISECT_REFS:
        return present(path, directory=True) and next(path.iterdir(), None) is not None
    return present(path, directory=False)


def found_markers(git_dir: Path) -> set[str]:
    return {name for name, path in marker_paths(git_dir).items() if marker_present(name, path)}
