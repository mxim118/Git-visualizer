"""Immutable request, groups and messages for the bounded interactive plan."""
from dataclasses import dataclass, field
from enum import Enum

from git_visualizer.domain.models.repository_location import RepositoryLocation
from git_visualizer.domain.models.commit import is_full_commit_hash

MAX_GROUP_MESSAGE_BYTES = 64 * 1024


class ReplayAction(str, Enum):
    PICK = "pick"
    DROP = "drop"
    SQUASH = "squash"
    FIXUP = "fixup"


@dataclass(frozen=True, kw_only=True)
class ReplayRow:
    oid: str
    subject: str
    message_safe: bool = True
    fixup_safe: bool = True
    source_message: str | None = field(default=None, repr=False)


@dataclass(frozen=True, kw_only=True)
class ReplayStep:
    oid: str
    action: ReplayAction


@dataclass(frozen=True, kw_only=True)
class ReplayGroup:
    """Drop rows never form a target or interrupt a group."""
    steps: tuple[ReplayStep, ...]

    @property
    def anchor(self) -> str:
        return self.steps[0].oid

    @property
    def has_squash(self) -> bool:
        return any(step.action is ReplayAction.SQUASH for step in self.steps)

    @property
    def combined(self) -> bool:
        return len(self.steps) > 1


def replay_groups(steps: tuple[ReplayStep, ...]) -> tuple[ReplayGroup, ...]:
    groups: list[list[ReplayStep]] = []
    for step in steps:
        if step.action is ReplayAction.DROP:
            continue
        if step.action is ReplayAction.PICK:
            groups.append([step])
        elif step.action in (ReplayAction.SQUASH, ReplayAction.FIXUP):
            if not groups:
                raise ValueError("The first retained commit must be pick")
            groups[-1].append(step)
        else:
            raise ValueError("Unknown rebase action")
    if not groups:
        raise ValueError("At least one commit must remain")
    return tuple(ReplayGroup(steps=tuple(items)) for items in groups)


def native_fixup_message_safe(raw: bytes) -> bool:
    """The conservative common raw-message subset proven on Git 2.23/2.56.

    Old native fixup uses stripspace semantics; literal comment lines, missing
    final LF, repeated blank lines and trailing whitespace can be lost.
    """
    try:
        text = raw.decode("utf-8", "strict")
        message_bytes(text)
    except (UnicodeError, ValueError):
        return False
    if any((value < 32 and value not in (9, 10)) or value == 127 for value in raw):
        return False
    if (not raw.endswith(b"\n") or raw.startswith(b"\n") or raw.endswith(b"\n\n") or b"\n\n\n" in raw):
        return False
    return all(not line.lstrip().startswith(b"#") and line.rstrip(b" \t") == line for line in raw[:-1].split(b"\n"))


def message_bytes(text: str) -> bytes:
    """Exact confirmed UTF-8 bytes, including any leading/trailing LF/spaces."""
    if not isinstance(text, str) or not text.strip() or "\0" in text or "\r" in text:
        raise ValueError("The group message must be nonempty UTF-8 text with LF")
    raw = text.encode("utf-8", "strict")
    if len(raw) > MAX_GROUP_MESSAGE_BYTES:
        raise ValueError("The group message exceeds 64 KiB")
    return raw


@dataclass(frozen=True, kw_only=True)
class ReplayGroupMessage:
    steps: tuple[ReplayStep, ...]
    text: str = field(repr=False)

    def raw(self) -> bytes:
        return message_bytes(self.text)


@dataclass(frozen=True, kw_only=True)
class RebasePreview:
    location: RepositoryLocation
    branch: str
    base: str
    head: str
    rows: tuple[ReplayRow, ...]
    published: bool
    fingerprint: str


@dataclass(frozen=True, kw_only=True)
class InteractiveRebasePlan:
    preview: RebasePreview
    steps: tuple[ReplayStep, ...]
    messages: tuple[ReplayGroupMessage, ...] = ()

    def groups(self) -> tuple[ReplayGroup, ...]:
        return replay_groups(self.steps)

    def validate(self) -> None:
        original = tuple(row.oid for row in self.preview.rows)
        if not (1 <= len(original) <= 100) or len(set(original)) != len(original):
            raise ValueError("Invalid source range")
        if any(not is_full_commit_hash(oid) for oid in (*original, self.preview.base, self.preview.head)):
            raise ValueError("Invalid commit identity")
        if len(self.steps) != len(original) or set(x.oid for x in self.steps) != set(original):
            raise ValueError("Each source commit must occur exactly once")
        if any(not isinstance(x.action, ReplayAction) for x in self.steps):
            raise ValueError("Unknown rebase action")
        groups = self.groups()
        expected = {group.steps for group in groups if group.has_squash}
        actual = {item.steps for item in self.messages}
        if expected != actual or len(actual) != len(self.messages):
            raise ValueError("Confirm the exact message for each current Squash group")
        for item in self.messages:
            item.raw()
        rows = {row.oid: row for row in self.preview.rows}
        for group in groups:
            anchor = rows[group.anchor]
            if group.has_squash:
                # The original pick may stop before the combined commit exists.
                # It must have a representable message for that native Continue.
                if anchor.source_message is None:
                    raise ValueError("The first message cannot be supplied safely if the group stops")
                message_bytes(anchor.source_message)
            elif group.combined:
                if not anchor.fixup_safe:
                    raise ValueError("Native Fixup cannot guarantee the original message; use explicit Squash")
            elif not anchor.message_safe:
                raise ValueError("An original message cannot be guaranteed")
        if tuple(x.oid for x in self.steps) == original and all(x.action is ReplayAction.PICK for x in self.steps):
            raise ValueError("The plan has no changes")
