"""Verify the native rebase phase against a private, approved group plan.

Git has two different kinds of message-editor invocation: a clean final
squash, and a stopped step's Continue (even an intermediate fixup). After a
conflicting member is continued, current-fixups starts a NEW segment while
rewritten-pending still identifies the whole group. Never infer the group
from the editor filename, invocation ordinal, or a commit subject.
"""
import base64
import re
from dataclasses import dataclass, field
from pathlib import Path

from git_visualizer.domain.models.interactive_rebase import (
    ReplayAction, ReplayStep, replay_groups, message_bytes, native_fixup_message_safe,
)
from git_visualizer.infrastructure.git.replay_receipt import _check_path
from git_visualizer.infrastructure.git.rebase_state import _scalar, _counts

MAX_TODO_BYTES = 1024 * 1024
MAX_PHASE_MESSAGE = 2 * MAX_TODO_BYTES
OID = re.compile(r"[0-9a-f]{4,64}\Z")
FULL = re.compile(r"[0-9a-f]{40}\Z")
ACTIONS = ("pick", "drop", "squash", "fixup")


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
        command = {"p": "pick", "d": "drop", "s": "squash", "f": "fixup"}.get(command, command)
        if command not in allowed or not OID.fullmatch(oid):
            raise ValueError("Unexpected todo command")
        result.append((command, oid))
        if len(result) > 10000:
            raise ValueError("Todo bound exceeded")
    return tuple(result)


def _read(path, *, optional=False, limit=MAX_TODO_BYTES):
    try:
        info = _check_path(path)
    except FileNotFoundError:
        if optional:
            return None
        raise
    if info.st_size > limit:
        raise ValueError("Oversized replay metadata")
    with path.open("rb") as file:
        raw = file.read(limit + 1)
    if len(raw) > limit:
        raise ValueError("Oversized replay metadata")
    after = _check_path(path)
    if (after.st_dev, after.st_ino, after.st_size, after.st_mtime_ns) != (
            info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns):
        raise ValueError("Replay metadata changed")
    return raw


def read_todo(path, allowed=("pick",)):
    return parse_todo(_read(path), allowed)


def _metadata(directory, receipt):
    for name, value in (("head-name", receipt["branch"]), ("orig-head", receipt["head"]),
                        ("onto", receipt["base"])):
        if _scalar(directory / name) != value:
            raise ValueError("Replay identity mismatch")


def _full(oid):
    if not isinstance(oid, str) or not FULL.fullmatch(oid):
        raise ValueError("Expected full SHA-1 identity")
    return oid


def _rows(items):
    if not isinstance(items, (list, tuple)):
        raise ValueError("Invalid approved rows")
    result = []
    for row in items:
        if not isinstance(row, (list, tuple)) or len(row) != 2 or row[0] not in ACTIONS:
            raise ValueError("Invalid approved command")
        result.append((row[0], _full(row[1])))
    return tuple(result)


def _raw_message(encoded):
    if not isinstance(encoded, str):
        raise ValueError("Invalid approved message")
    raw = base64.b64decode(encoded, validate=True)
    if message_bytes(raw.decode("utf-8", "strict")) != raw:
        raise ValueError("Invalid approved message bytes")
    return raw


@dataclass(frozen=True)
class NativeGroup:
    rows: tuple[tuple[str, str], ...]
    message: bytes | None = field(default=None, repr=False)

    @property
    def anchor(self):
        return self.rows[0][1]

    @property
    def oids(self):
        return tuple(oid for _, oid in self.rows)

    @property
    def combined(self):
        return len(self.rows) > 1

    @property
    def has_squash(self):
        return any(action == "squash" for action, _ in self.rows)


@dataclass(frozen=True)
class ApprovedPlan:
    original: tuple[str, ...]
    steps: tuple[tuple[str, str], ...]
    groups: tuple[NativeGroup, ...]

    def group_for(self, oid):
        for group in self.groups:
            if oid in group.oids:
                return group
        raise ValueError("The source is not retained in the plan")

    def index(self, oid):
        for i, (_, value) in enumerate(self.steps):
            if value == oid:
                return i
        raise ValueError("The source is not in the approved plan")


def approved_plan(data):
    original = tuple(_full(x) for x in data["original"])
    steps = _rows(data["steps"])
    if (not 1 <= len(original) <= 100 or len(steps) != len(original)
            or len(set(original)) != len(original) or set(oid for _, oid in steps) != set(original)):
        raise ValueError("Invalid owned plan")
    groups = tuple(tuple((s.action.value, s.oid) for s in group.steps)
                   for group in replay_groups(tuple(ReplayStep(oid=oid, action=ReplayAction(action))
                                                    for action, oid in steps)))
    messages = {}
    for value in data.get("group_messages", []):
        members = _rows(value["members"])
        if members in messages:
            raise ValueError("Duplicate group message")
        messages[members] = _raw_message(value["text"])
    expected = {group for group in groups if any(action == "squash" for action, _ in group)}
    if set(messages) != expected:
        raise ValueError("Missing or unrelated confirmed group text")
    return ApprovedPlan(original, steps, tuple(NativeGroup(g, messages.get(g)) for g in groups))


def _id_list(path):
    raw = _read(path, optional=True)
    if raw is None or raw == b"":
        return ()
    if not raw.endswith(b"\n"):
        raise ValueError("Incomplete rewritten-pending")
    return tuple(_full(line.decode("ascii")) for line in raw[:-1].split(b"\n"))


def _rewritten_list(path):
    raw = _read(path, optional=True)
    if raw is None or not raw:
        return ()
    if not raw.endswith(b"\n"):
        raise ValueError("Incomplete rewritten-list")
    result = []
    for line in raw[:-1].split(b"\n"):
        fields = line.decode("ascii").split(" ")
        if len(fields) != 2:
            raise ValueError("Invalid rewritten-list")
        result.append((_full(fields[0]), _full(fields[1])))
    if len({old for old, _ in result}) != len(result):
        raise ValueError("Repeated rewritten source")
    return tuple(result)


def _fixups(path):
    raw = _read(path, optional=True)
    if raw is None:
        return ()
    if not raw:
        raise ValueError("Empty current-fixups")
    result = []
    for line in raw.splitlines():
        fields = line.decode("ascii").split(" ")
        if len(fields) != 2 or fields[0] not in ("squash", "fixup"):
            raise ValueError("Unknown current-fixups member")
        result.append((fields[0], _full(fields[1])))
    return tuple(result)


def _history(data, plan, current_index):
    """Effective explicit Skip and completed interrupted-member ledger.

    An in-flight Continue counts only once native evidence has advanced past
    that stopped member and our scoped editor has actually been invoked.
    """
    resumed = list(data.get("resumed_members", ()))
    skipped = list(data.get("skipped", ()))
    if len(set(resumed)) != len(resumed) or len(set(skipped)) != len(skipped):
        raise ValueError("Duplicate replay progress")
    for oid in resumed:
        group = plan.group_for(oid)
        if oid == group.anchor or plan.index(oid) >= current_index:
            raise ValueError("Invalid resumed group segment")
    for oid in skipped:
        if plan.group_for(oid).combined or plan.index(oid) >= current_index:
            raise ValueError("Invalid skipped source")
    pending = data.get("pending")
    if pending:
        if len(pending) != 2 or pending[0] not in ("continue", "skip", "abort"):
            raise ValueError("Invalid replay action")
        action, oid = pending
        i = plan.index(oid)
        group = plan.group_for(oid)
        if i > current_index:
            raise ValueError("The replay moved backwards")
        if action == "skip" and group.combined:
            raise ValueError("A combined group cannot be skipped")
        if i < current_index:
            if action == "abort":
                raise ValueError("Unexpected step after abort")
            if action == "skip" and oid not in skipped:
                skipped.append(oid)
            if action == "continue" and oid != group.anchor and oid not in resumed:
                permit = data.get("command") or {}
                if (permit.get("kind") != "continue" or permit.get("begin") != i or oid not in permit.get("edited", ())
                        or not any(edit.get("source") == oid and edit.get("permit") == permit.get("token")
                                   for edit in data.get("edits", ()))):
                    raise ValueError("No matching interrupted member editor")
                resumed.append(oid)
    return tuple(resumed), tuple(skipped)


@dataclass(frozen=True)
class NativePhase:
    plan: ApprovedPlan
    group: NativeGroup
    current: str
    action: str
    index: int
    member_index: int
    stopped: bool
    head: str
    resumed: tuple[str, ...]
    skipped: tuple[str, ...]
    segment: tuple[tuple[str, str], ...]

    @property
    def last_member(self):
        return self.member_index == len(self.group.rows) - 1

    @property
    def cannot_preserve_tail(self):
        """A real native conflict can reset the squash-message accumulator.

        If only clean fixups follow, native Git may never call an editor
        again and old versions can strip the confirmed bytes. Don't launch
        such a Continue; user may Abort and explicitly choose final Squash.
        """
        remaining = self.group.rows[self.member_index + 1:]
        return (self.stopped and self.member_index > 0 and self.group.message is not None
                and bool(remaining) and all(a == "fixup" for a, _ in remaining)
                and not native_fixup_message_safe(self.group.message))


def read_phase(gitdir: Path, data) -> NativePhase:
    directory = gitdir / "rebase-merge"
    _check_path(directory, directory=True)
    _metadata(directory, data)
    plan = approved_plan(data)
    if data["phase"] != "installed":
        raise ValueError("The approved sequence has not been installed")
    for name in ("autostash", "update-refs"):
        if _read(directory / name, optional=True, limit=65536) is not None:
            raise ValueError("Unapproved rebase mode")
    done = read_todo(directory / "done", ACTIONS)
    todo = read_todo(directory / "git-rebase-todo", ACTIONS)
    if not done or done + todo != plan.steps or done[-1][0] == "drop":
        raise ValueError("The native plan differs from the approved group plan")
    index = len(done) - 1
    number, total = _counts(directory, "msgnum", "end")
    if number != len(done) or total != len(plan.steps):
        raise ValueError("The native replay counters disagree")
    action, current = done[-1]
    group = plan.group_for(current)
    member_index = group.oids.index(current)
    resumed, skipped = _history(data, plan, index)
    if current in skipped:
        raise ValueError("Current source has already been skipped")
    head = _full(_scalar(gitdir / "HEAD"))
    # The source pending list covers the whole group even after Git resets
    # current-fixups at a continued member. Both are independently checked.
    if _id_list(directory / "rewritten-pending") != group.oids[:member_index]:
        raise ValueError("The pending rewritten sources do not prove this group")
    previous = tuple(g for g in plan.groups if plan.index(g.anchor) < plan.index(group.anchor))
    previous_ids = tuple(oid for g in previous for oid in g.oids)
    rewrites = _rewritten_list(directory / "rewritten-list")
    seen = {old: new for old, new in rewrites}
    if tuple(old for old, _ in rewrites) != tuple(oid for oid in previous_ids if oid in seen):
        raise ValueError("Rewritten sources do not match previous groups")
    for earlier in previous:
        if earlier.combined and (any(oid not in seen for oid in earlier.oids)
                                 or len({seen[oid] for oid in earlier.oids}) != 1):
            raise ValueError("An earlier combined group has no complete rewrite evidence")

    segment_start = 1
    for oid in resumed:
        if oid in group.oids:
            segment_start = max(segment_start, group.oids.index(oid) + 1)
    segment = group.rows[segment_start:member_index+1] if member_index else ()
    if _fixups(directory / "current-fixups") != segment:
        raise ValueError("Current native fixup segment differs from approved progress")
    has_squash_file = _read(directory / "message-squash", optional=True, limit=MAX_PHASE_MESSAGE) is not None
    has_fixup_file = _read(directory / "message-fixup", optional=True, limit=MAX_PHASE_MESSAGE) is not None
    if has_squash_file != bool(member_index) or has_fixup_file != (
            bool(member_index) and all(a == "fixup" for a, _ in segment)):
        raise ValueError("Unverified message accumulator phase")

    stopped_raw = _read(directory / "stopped-sha", optional=True, limit=128)
    stopped = stopped_raw is not None
    if stopped:
        short = _scalar(directory / "stopped-sha")
        if not OID.fullmatch(short) or not current.startswith(short):
            raise ValueError("Stopped source differs from the approved member")
    rebase_head = _read(gitdir / "REBASE_HEAD", optional=True, limit=128)
    if rebase_head is not None and _scalar(gitdir / "REBASE_HEAD") != current:
        raise ValueError("Unexpected REBASE_HEAD")
    if stopped and rebase_head is None and _scalar(directory / "stopped-sha") != current:
        raise ValueError("Stopped abbreviation is not independently identified")
    cherry = _read(gitdir / "CHERRY_PICK_HEAD", optional=True, limit=128)
    if cherry is not None and _scalar(gitdir / "CHERRY_PICK_HEAD") != current:
        raise ValueError("Unexpected CHERRY_PICK_HEAD")
    amend = _read(directory / "amend", optional=True, limit=128)
    if bool(amend is not None) != bool(stopped and member_index):
        raise ValueError("Unverified native amend phase")
    if amend is not None and _scalar(directory / "amend") != head:
        raise ValueError("Native amend target is not the detached HEAD")
    if stopped and _read(directory / "message", optional=True, limit=MAX_PHASE_MESSAGE) is None:
        raise ValueError("Missing stopped native message")
    return NativePhase(plan, group, current, action, index, member_index, stopped, head,
                       resumed, skipped, segment)
