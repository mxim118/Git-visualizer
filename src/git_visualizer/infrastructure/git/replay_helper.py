"""The fixed early entry point for installing an already approved todo.

This module deliberately does not import Qt, read Git configuration, run a
process or accept a command language. The only write target is Git's verified
regular rebase-merge/git-rebase-todo in the receipt's own checkout.
"""
import base64
import json
import os
import re
import sys
import tempfile
from pathlib import Path

from git_visualizer.infrastructure.git.replay_receipt import (
    Receipt, _check_path, _private_directory, _protect, reconstruct_location,
)
from git_visualizer.infrastructure.git.rebase_state import _scalar

HELPER_FLAG = "--internal-git-helper"
MAX_TODO_BYTES = 1024 * 1024
OID = re.compile(r"[0-9a-f]{4,64}\Z")


def parse_todo(raw, allowed=("pick",)):
    if len(raw) > MAX_TODO_BYTES or b"\0" in raw or (raw and not raw.endswith(b"\n")):
        raise ValueError("Invalid todo bytes")
    result = []
    for line in raw.split(b"\n"):
        line = line.rstrip(b"\r").lstrip()
        if not line or line.startswith(b"#"):
            continue
        fields = line.split(None, 2)
        if len(fields) < 2:
            raise ValueError("Invalid todo record")
        command, oid = fields[0].decode("ascii"), fields[1].decode("ascii")
        if command == "p":
            command = "pick"
        if command == "d":
            command = "drop"
        if command not in allowed or not OID.fullmatch(oid):
            raise ValueError("Unexpected todo command")
        result.append((command, oid))
        if len(result) > 10000:
            raise ValueError("Todo bound exceeded")
    return tuple(result)


def read_todo(path, allowed=("pick",)):
    _check_path(path)
    with path.open("rb") as f:
        return parse_todo(f.read(MAX_TODO_BYTES + 1), allowed)


def _metadata(directory, receipt):
    for name, value in (("head-name", receipt["branch"]), ("orig-head", receipt["head"]),
                        ("onto", receipt["base"])):
        if _scalar(directory / name) != value:
            raise ValueError("Replay identity mismatch")


def install_todo(target, data, receipt):
    if data["phase"] != "prepared" or data["nonce"] != os.environ.get("GV_REPLAY_NONCE"):
        raise ValueError("No matching one-shot approval")
    location = receipt.location
    if Path.cwd().resolve(strict=True) != location.worktree.path:
        raise ValueError("Wrong checkout")
    directory = location.git_dir.path / "rebase-merge"
    _check_path(directory, directory=True)
    expected = directory / "git-rebase-todo"
    target = target.absolute()
    if target.resolve(strict=True) != expected or not target.samefile(expected):
        raise ValueError("Wrong editor target")
    old_info = _check_path(expected)
    _metadata(directory, data)
    with expected.open("rb") as f:
        raw = f.read(MAX_TODO_BYTES + 1)
    original = data["original"]
    actual = parse_todo(raw)
    if actual != tuple(("pick", oid) for oid in original):
        raise ValueError("Git's todo does not match the confirmed source range")
    steps = data["steps"]
    if (len(steps) != len(original) or set(oid for _, oid in steps) != set(original)
            or not any(a == "pick" for a, _ in steps)
            or any(a not in ("pick", "drop") or len(oid) != 40 or not OID.fullmatch(oid) for a, oid in steps)):
        raise ValueError("Unsupported approved plan")
    content = "".join(f"{a} {oid}\n" for a, oid in steps).encode("ascii")
    fd, temp = tempfile.mkstemp(prefix="gv-todo-", dir=directory)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        latest = _check_path(expected)
        if (latest.st_dev, latest.st_ino, latest.st_size, latest.st_mtime_ns) != (
                old_info.st_dev, old_info.st_ino, old_info.st_size, old_info.st_mtime_ns):
            raise ValueError("Todo changed during approval")
        with expected.open("rb") as file:
            if file.read(MAX_TODO_BYTES + 1) != raw:
                raise ValueError("Todo changed during approval")
        _metadata(directory, data)
        if receipt.read() != data:
            raise ValueError("Approval changed")
        os.replace(temp, expected)
        # A crash in this narrow window leaves prepared/uncertain evidence; the
        # app refuses write actions instead of guessing that replay started.
        receipt.write(dict(data, phase="installed"))
    finally:
        Path(temp).unlink(missing_ok=True)


def install_message(target, data, receipt):
    if (data.get("phase") != "installed" or data["nonce"] != os.environ.get("GV_REPLAY_NONCE")
            or data.get("editor_used") or not data.get("pending") or data["pending"][0] != "continue"):
        raise ValueError("No matching commit editor approval")
    location = receipt.location
    if Path.cwd().resolve(strict=True) != location.worktree.path:
        raise ValueError("Wrong checkout")
    expected = location.git_dir.path / "COMMIT_EDITMSG"
    if target.resolve(strict=True) != expected or not target.samefile(expected):
        raise ValueError("Wrong message editor target")
    old = _check_path(expected)
    directory = location.git_dir.path / "rebase-merge"
    _check_path(directory, directory=True)
    _metadata(directory, data)
    done = read_todo(directory / "done", allowed=("pick", "drop"))
    todo = read_todo(directory / "git-rebase-todo", allowed=("pick", "drop"))
    if not done or done + todo != tuple(tuple(row) for row in data["steps"]) or done[-1] != ("pick", data["pending"][1]):
        raise ValueError("The expected commit phase changed")
    content = base64.b64decode(data["editor_message"], validate=True)
    if not content or len(content) > 65536 or b"\x00" in content:
        raise ValueError("Unsupported confirmed message")
    fd, temp = tempfile.mkstemp(prefix="gv-message-", dir=expected.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        current = _check_path(expected)
        if (current.st_dev, current.st_ino, current.st_size, current.st_mtime_ns) != (
                old.st_dev, old.st_ino, old.st_size, old.st_mtime_ns) or receipt.read() != data:
            raise ValueError("Editor target or approval changed")
        _metadata(directory, data)
        os.replace(temp, expected)
        receipt.write(dict(data, editor_used=True))
    finally:
        Path(temp).unlink(missing_ok=True)


def main(argv=None):
    """No stdout/stderr contains repository data, paths, or approval contents."""
    try:
        args = sys.argv[1:] if argv is None else argv
        if len(args) != 3 or args[0] != HELPER_FLAG or args[1] not in ("sequence", "message"):
            return 2
        path = Path(os.environ["GV_REPLAY_RECEIPT"])
        root = _private_directory()
        if root is None or path.parent != root or path.suffix != ".receipt":
            return 2
        _check_path(path)
        with path.open("rb") as f:
            encrypted = f.read(MAX_TODO_BYTES + 1)
        if len(encrypted) > MAX_TODO_BYTES:
            return 2
        data = json.loads(_protect(encrypted, True))
        receipt = Receipt(reconstruct_location(data["identity"]))
        if receipt.path() != path or receipt.read() != data:
            return 2
        install = install_todo if args[1] == "sequence" else install_message
        install(Path(args[2]), data, receipt)
        return 0
    except Exception:
        return 2


if __name__ == "__main__":
    sys.exit(main())
