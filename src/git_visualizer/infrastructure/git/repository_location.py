"""Resolve worktree and metadata directories using Git's actual cwd."""

import stat
from pathlib import Path

from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError


def directory_identity(path: Path) -> DirectoryIdentity:
    canonical = path.resolve(strict=True)
    evidence = canonical.stat()
    if not stat.S_ISDIR(evidence.st_mode) or not evidence.st_ino:
        raise OSError("Directory identity is unavailable")
    return DirectoryIdentity(path=canonical, device=evidence.st_dev, file_id=evidence.st_ino)


def read_location(runner, cwd: Path) -> RepositoryLocation:
    return _read_location(runner, cwd, verify_objects=False)


def read_replay_location(runner, cwd: Path, *, verify_object_path=None) -> RepositoryLocation:
    """Verify the actual object store as part of the fresh directory probe.

    A history-changing proof rejects alternate/promisor storage and overridden
    object paths, rather than doing the generic local-reader discovery twice.
    """
    return _read_location(runner, cwd, verify_objects=True, verify_object_path=verify_object_path)


def _read_location(runner, cwd, *, verify_objects, verify_object_path=None):
    # Git 2.23 and current Git return these paths in option order. Resolve
    # every directory identity independently, in one fresh CLI snapshot.
    args = ["rev-parse", "--show-toplevel", "--git-dir", "--git-common-dir"]
    if verify_objects:
        args += ["--git-path", "objects"]
    count = 4 if verify_objects else 3
    result = runner.run_bytes(args, cwd=cwd, max_bytes=count * 65536, read_only=True)
    try:
        raw = result.stdout
        if not raw.endswith(b"\n"):
            raise ValueError("Incomplete paths")
        rows = raw[:-1].split(b"\n")
        if len(rows) != count:
            # Previously each path rejected embedded LF. Never guess which
            # output line belongs to which physical directory.
            raise ValueError("Ambiguous directory paths")
        identities = []
        for row in rows:
            value = row.removesuffix(b"\r")
            if (len(row) + 1 > 65536 or not value or
                    b"\x00" in value or b"\r" in value):
                raise ValueError("Invalid metadata path")
            path = Path(value.decode("utf-8", errors="strict"))
            identities.append(directory_identity(cwd / path))
        location = RepositoryLocation(worktree=identities[0], git_dir=identities[1],
                                      common_dir=identities[2])
        if verify_objects:
            expected = location.common_dir.path / "objects"
            if identities[3].path != expected or directory_identity(expected) != identities[3]:
                raise ValueError("Unverified physical object storage")
            if verify_object_path is not None:
                # The stricter child writer also checks the lexical path
                # and every original component, not only the resolved ID.
                verify_object_path(cwd, rows[3].removesuffix(b"\r"), expected)
        return location
    except (OSError, RuntimeError, ValueError, UnicodeError) as error:
        raise GitOutputParseError(
            "Cannot verify repository directory identity", command=result.command
        ) from error
