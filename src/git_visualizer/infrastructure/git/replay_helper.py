"""Fixed early helper for a proven sequence or commit-message phase.

No Qt, subprocess, user command language, or arbitrary write targets. Raw
confirmed texts are read only from the encrypted app-private receipt.
"""
import base64
import hashlib
import json
import os
import sys
import tempfile
from pathlib import Path

from git_visualizer.domain.models.interactive_rebase import message_bytes, native_fixup_message_safe
from git_visualizer.infrastructure.git.replay_receipt import (
    Receipt, _check_path, _private_directory, _protect, reconstruct_location,
    MAX_RECEIPT_BYTES,
)
from git_visualizer.infrastructure.git.replay_phase import (
    parse_todo, read_todo, _metadata, approved_plan, read_phase,
    MAX_TODO_BYTES, MAX_PHASE_MESSAGE,
)

HELPER_FLAG = "--internal-git-helper"


def _command(data):
    permit = data.get("command")
    if (not isinstance(permit, dict) or data["nonce"] != os.environ.get("GV_REPLAY_NONCE")
            or not permit.get("token") or permit["token"] != os.environ.get("GV_REPLAY_COMMAND")
            or permit.get("kind") not in ("start", "continue", "skip")
            or not isinstance(permit.get("begin"), int)
            or not isinstance(permit.get("edited"), list)):
        raise ValueError("No matching one-shot replay command")
    plan = approved_plan(data)
    pending = data.get("pending")
    if permit["kind"] == "start":
        if permit["begin"] != -1 or pending is not None:
            raise ValueError("Invalid start command phase")
    elif (not pending or pending[0] != permit["kind"] or plan.index(pending[1]) != permit["begin"]):
        raise ValueError("The authorized child does not match the stopped step")
    edited = permit["edited"]
    if len(edited) > 100 or len(set(edited)) != len(edited):
        raise ValueError("Invalid per-command editor progress")
    positions = [plan.index(oid) for oid in edited]
    if positions != sorted(positions) or any(i < permit["begin"] or
            (i == permit["begin"] and permit["kind"] != "continue") for i in positions):
        raise ValueError("Editor progress is outside the authorized child")
    records = data.get("edits", ())
    if any(not any(item.get("source") == oid and item.get("permit") == permit["token"] for item in records)
           for oid in edited):
        raise ValueError("Missing durable editor evidence")
    return permit


def _checkout(receipt):
    location = receipt.location
    if Path.cwd().resolve(strict=True) != location.worktree.path:
        raise ValueError("Wrong checkout")
    return location


def _same_info(a, b):
    return (a.st_dev, a.st_ino, a.st_size, a.st_mtime_ns) == (
        b.st_dev, b.st_ino, b.st_size, b.st_mtime_ns)


def _target(location, target, relative):
    expected = location.git_dir.path / relative
    if target.resolve(strict=True) != expected or not target.samefile(expected):
        raise ValueError("Wrong editor target")
    return expected, _check_path(expected)


def _target_bytes(path, limit):
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Editor target exceeds its verified limit")
    return raw


def _replace(expected, old_info, original, content, prefix, limit, check):
    fd, temp = tempfile.mkstemp(prefix=prefix, dir=expected.parent)
    try:
        with os.fdopen(fd, "wb") as file:
            file.write(content)
            file.flush()
            os.fsync(file.fileno())
        if not _same_info(_check_path(expected), old_info) or _target_bytes(expected, limit) != original:
            raise ValueError("Editor target changed")
        check()
        os.replace(temp, expected)
    finally:
        Path(temp).unlink(missing_ok=True)


def install_todo(target, data, receipt):
    permit = _command(data)
    if data["phase"] != "prepared" or permit["kind"] != "start" or permit["begin"] != -1 or permit["edited"]:
        raise ValueError("No prepared sequence approval")
    location = _checkout(receipt)
    directory = location.git_dir.path / "rebase-merge"
    _check_path(directory, directory=True)
    expected, old = _target(location, target, "rebase-merge/git-rebase-todo")
    _metadata(directory, data)
    raw = _target_bytes(expected, MAX_TODO_BYTES)
    plan = approved_plan(data)
    if parse_todo(raw) != tuple(("pick", oid) for oid in plan.original):
        raise ValueError("Git's todo does not match the confirmed source range")
    # Exact approved order and native commands; never translate a fixup.
    content = "".join(f"{action} {oid}\n" for action, oid in plan.steps).encode("ascii")
    def check():
        _metadata(directory, data)
        if receipt.read() != data:
            raise ValueError("Approval changed")
    _replace(expected, old, raw, content, "gv-todo-", MAX_TODO_BYTES, check)
    # A crash in this window leaves a prepared/ambiguous receipt, not a
    # permit to execute the next action on potentially uninstalled data.
    receipt.write(dict(data, phase="installed"))


def install_message(target, data, receipt):
    permit = _command(data)
    location = _checkout(receipt)
    expected, old = _target(location, target, "COMMIT_EDITMSG")
    phase = read_phase(location.git_dir.path, data)
    pending = data.get("pending")
    if phase.current in permit["edited"] or len(permit["edited"]) >= 100:
        raise ValueError("Repeated message editor invocation")
    if phase.stopped:
        if (permit["kind"] != "continue" or phase.index != permit["begin"]
                or pending != ["continue", phase.current] or phase.cannot_preserve_tail):
            raise ValueError("No approval for this stopped group phase")
        if phase.member_index and phase.group.has_squash:
            content, role = phase.group.message, "group"
        else:
            content = base64.b64decode(data["editor_message"], validate=True)
            role = "anchor" if phase.group.combined else "pick"
            if phase.member_index and not native_fixup_message_safe(content):
                raise ValueError("Native Fixup cannot guarantee the original message")
    else:
        # A clean editor belongs ONLY to the final member of a segment
        # containing a native squash, including groups reached in the same
        # Continue/Skip process. Old Git need not emit REBASE_HEAD here.
        if (phase.index <= permit["begin"] or not phase.last_member
                or not phase.member_index or not phase.group.has_squash
                or not any(a == "squash" for a, _ in phase.segment)):
            raise ValueError("Unexpected clean commit editor phase")
        content, role = phase.group.message, "group"
    if content is None or message_bytes(content.decode("utf-8", "strict")) != content:
        raise ValueError("Invalid confirmed commit message")
    edits = list(data.get("edits", ()))
    if len(edits) >= 400:
        raise ValueError("Editor progress exceeds its bound")
    raw = _target_bytes(expected, MAX_PHASE_MESSAGE)
    def check():
        if receipt.read() != data or read_phase(location.git_dir.path, data) != phase:
            raise ValueError("The approved editor phase changed")
    _replace(expected, old, raw, content, "gv-message-", MAX_PHASE_MESSAGE, check)
    edits.append(dict(source=phase.current, anchor=phase.group.anchor, role=role, permit=permit["token"],
                      digest=hashlib.sha256(content).hexdigest()))
    updated_permit = dict(permit, edited=[*permit["edited"], phase.current])
    receipt.write(dict(data, edits=edits, command=updated_permit))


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
        with path.open("rb") as file:
            encrypted = file.read(MAX_RECEIPT_BYTES + 1)
        if len(encrypted) > MAX_RECEIPT_BYTES:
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
