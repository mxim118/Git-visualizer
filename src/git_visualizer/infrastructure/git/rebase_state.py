"""Read the documented on-disk evidence for a stopped, ordinary rebase (FR-GITOPS-04)."""

import re
import stat
from collections.abc import Mapping
from pathlib import Path

from git_visualizer.domain.models.commit import is_full_commit_hash
from git_visualizer.domain.models.operation import (
    GitOperationKind, GitOperationState, RebaseStep, REASON_AM,
    REASON_AMBIGUOUS_MARKERS, REASON_REBASE,
)


def unknown() -> GitOperationState:
    return GitOperationState(kind=GitOperationKind.UNKNOWN, reason=REASON_AMBIGUOUS_MARKERS)


def _unsupported(reason: str) -> GitOperationState:
    return GitOperationState(kind=GitOperationKind.UNSUPPORTED, reason=reason)


def present(path: Path, *, directory: bool = False) -> bool:
    """Only absence counts as absent; unreadable/wrong-kind metadata is ambiguous."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return False
    if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
        raise ValueError("redirected metadata")
    if not (stat.S_ISDIR(info.st_mode) if directory else stat.S_ISREG(info.st_mode)):
        raise ValueError("unexpected metadata type")
    return True


def _scalar(path: Path) -> str:
    if not present(path):
        raise ValueError("missing step metadata")
    with path.open("rb") as stream:
        raw = stream.read(8193)
    if len(raw) > 8192:
        raise ValueError("invalid scalar metadata")
    value = raw.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8")
    if not value or any(c in value for c in "\x00\r\n"):
        raise ValueError("invalid scalar metadata")
    return value


def read_oid(path: Path) -> str:
    value = _scalar(path)
    if not is_full_commit_hash(value):
        raise ValueError("invalid object name")
    return value


def _branch(ref: str) -> str:
    prefix = "refs/heads/"
    if not ref.startswith(prefix):
        raise ValueError("not a local branch")
    name = ref[len(prefix):]
    if (not name or name.startswith("-") or name.endswith(".") or ".." in name
            or "@{" in name or any(ord(c) < 33 or ord(c) == 127 or c in "~^:?*[\\" for c in name)
            or any(not part or part.startswith(".") or part.endswith(".lock") for part in name.split("/"))):
        raise ValueError("invalid branch metadata")
    return name


_EDIT_COMMANDS = frozenset(b"edit e reword r squash s fixup f exec x break b drop d label l reset t merge m update-ref u noop".split())


class _InteractiveStep(ValueError):
    pass


def _picks(path: Path) -> str | None:
    """Inspect command tokens only, never evaluate a todo. Ignore commit subjects."""
    if not present(path):
        raise ValueError("missing todo/done")
    last = None
    with path.open("rb") as stream:
        while chunk := stream.readline(16384):
            fields = chunk.split(None, 2)
            if fields and not fields[0].startswith(b"#"):
                if fields[0] in _EDIT_COMMANDS:
                    raise _InteractiveStep
                if len(fields) < 2 or fields[0] not in (b"pick", b"p") or not re.fullmatch(b"[0-9a-f]{4,64}", fields[1]):
                    raise ValueError("unrecognized todo record")
                last = fields[1].decode("ascii")
            elif not fields and len(chunk) == 16384:
                raise ValueError("unrecognized todo record")
            while len(chunk) == 16384 and not chunk.endswith(b"\n"):
                chunk = stream.readline(16384)
    return last


def _counts(directory: Path, first: str, second: str) -> tuple[int | None, int | None]:
    paths = (directory / first, directory / second)
    seen = tuple(present(path) for path in paths)
    if seen == (False, False):
        return None, None
    if seen != (True, True):
        raise ValueError("partial step counters")
    values = tuple(_scalar(path) for path in paths)
    if not all(re.fullmatch(r"[1-9][0-9]{0,17}", value) for value in values):
        raise ValueError("invalid step counters")
    index, total = map(int, values)
    if index > total:
        raise ValueError("inconsistent step counters")
    return index, total


def classify_rebase(markers: Mapping[str, Path], found: set[str]) -> GitOperationState:
    """Called only for rebase metadata. Never expose actions on ambiguous evidence."""
    dirs = found & {"rebase-merge", "rebase-apply"}
    if len(dirs) != 1 or found - dirs - {"REBASE_HEAD", "CHERRY_PICK_HEAD"}:
        return unknown()
    name = next(iter(dirs))
    directory = markers[name]
    try:
        if name == "rebase-apply":
            rebasing, applying = present(directory / "rebasing"), present(directory / "applying")
            if applying and not rebasing:
                return _unsupported(REASON_AM) if not (found - dirs) else unknown()
            if applying or not rebasing:
                return unknown()
        head_name = _scalar(directory / "head-name")
        if head_name == "detached HEAD":
            return _unsupported(REASON_REBASE)
        branch = _branch(head_name)
        onto, original = read_oid(directory / "onto"), read_oid(directory / "orig-head")
        if len(onto) != len(original):
            return unknown()
        if any(present(directory / flag) for flag in ("autostash", "update-refs", "amend")):
            return _unsupported(REASON_REBASE)
        head = read_oid(markers["REBASE_HEAD"]) if "REBASE_HEAD" in found else None
        if name == "rebase-merge":
            done = _picks(directory / "done")
            _picks(directory / "git-rebase-todo")
            stopped = _scalar(directory / "stopped-sha")
            # Git 2.23 writes an abbreviation here, unlike current Git.
            step = head or done or stopped
            if (not done or not is_full_commit_hash(step)
                    or not re.fullmatch(r"[0-9a-f]{4,64}", stopped)
                    or not step.startswith(stopped) or not step.startswith(done)):
                return unknown()
            number, total = _counts(directory, "msgnum", "end")
        else:
            step = read_oid(directory / "original-commit")
            number, total = _counts(directory, "next", "last")
        if (len(step) != len(onto) or head is not None and head != step
                or "CHERRY_PICK_HEAD" in found and read_oid(markers["CHERRY_PICK_HEAD"]) != step):
            return unknown()
        return GitOperationState(kind=GitOperationKind.REBASE,
                                 rebase=RebaseStep(backend=name, branch=branch, onto=onto,
                                                 original_head=original, commit=step,
                                                 number=number, total=total))
    except _InteractiveStep:
        return _unsupported(REASON_REBASE)
    except (OSError, ValueError):
        return unknown()
