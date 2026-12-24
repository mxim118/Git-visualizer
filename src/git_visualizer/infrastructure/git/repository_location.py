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
    def one(option: str) -> DirectoryIdentity:
        result = runner.run_bytes(
            ["rev-parse", option], cwd=cwd, max_bytes=65536, read_only=True
        )
        raw = result.stdout
        try:
            if not raw.endswith(b"\n"):
                raise ValueError("Incomplete path")
            value = raw.removesuffix(b"\n").removesuffix(b"\r")
            if not value or b"\x00" in value or b"\n" in value or b"\r" in value:
                raise ValueError("Invalid metadata path")
            path = Path(value.decode("utf-8", errors="strict"))
            return directory_identity(cwd / path)
        except (OSError, RuntimeError, ValueError, UnicodeError) as error:
            raise GitOutputParseError(
                "Cannot verify repository directory identity", command=result.command
            ) from error

    return RepositoryLocation(
        worktree=one("--show-toplevel"),
        git_dir=one("--git-dir"),
        common_dir=one("--git-common-dir"),
    )
