"""Strict raw protocols for direct two-tree comparison and ref resolution."""
import re

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import ComparedFile, FileChange
from git_visualizer.domain.models.branch import is_comparable_branch_ref, validate_branch_pair
from git_visualizer.infrastructure.git.git_errors import (
    BranchPairUnavailable, GitOutputParseError, GitReadLimitError,
)

MAX_COMPARISON_FILES = 10_000
COMPARISON_OUTPUT_BYTES = 64 * 1024 * 1024
REF_PAIR_ARGUMENTS = (
    "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)%00",
    "refs/heads/", "refs/remotes/",
)
_PREFIXES = (b"refs/heads/", b"refs/remotes/")
_OID = re.compile(rb"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")
_SCORE = re.compile(rb"[RC][0-9]{1,3}\Z")
_COUNT = re.compile(rb"[0-9]{1,20}\Z")
_TYPES = {
    b"A": FileChangeType.ADDED, b"M": FileChangeType.MODIFIED,
    b"D": FileChangeType.DELETED, b"T": FileChangeType.TYPE_CHANGED,
    b"R": FileChangeType.RENAMED, b"C": FileChangeType.COPIED,
}


def _records(raw: bytes, sep: bytes, command=()):
    """Bounded input; iterate separators without allocating a token list."""
    if raw and not raw.endswith(sep):
        raise GitOutputParseError("Missing final record separator", command=command)
    offset = 0
    while offset < len(raw):
        end = raw.index(sep, offset)
        yield raw[offset:end]
        offset = end + 1


def resolve_ref_pair(raw: bytes, refs: tuple[str, str], *, command=()) -> tuple[str, str]:
    validate_branch_pair(refs)
    a, b = _resolve_refs(raw, refs, command=command)
    return a, b


def resolve_ref_tip(raw: bytes, ref: str, *, command=()) -> str:
    if not is_comparable_branch_ref(ref):
        raise ValueError("Invalid full branch ref")
    return _resolve_refs(raw, (ref,), command=command)[0]


def _resolve_refs(raw, refs, *, command):
    wanted = tuple(ref.encode("utf-8") for ref in refs)
    found = {}
    seen = set()
    for row in _records(raw, b"\n", command):
        fields = row.split(b"\0", 3)
        if len(fields) != 4 or fields[-1]:
            raise GitOutputParseError("Malformed ref record", command=command)
        name, oid, symref, _ = fields
        if (not any(name.startswith(p) and len(name) > len(p) for p in _PREFIXES)
                or any(c < 33 or c == 127 for c in name)
                or name in seen or not _OID.fullmatch(oid)):
            raise GitOutputParseError("Malformed or duplicate ref", command=command)
        seen.add(name)
        if name in wanted and not symref:
            found[name] = oid.decode("ascii")
    if len(found) != len(wanted):
        raise BranchPairUnavailable("Selected branch ref disappeared or is symbolic", command=command)
    return tuple(found[name] for name in wanted)


def _next(tokens, command):
    value = next(tokens, None)
    if not value:
        raise GitOutputParseError("Missing comparison path or field", command=command)
    return value


def parse_comparison_names(raw: bytes, *, command=()) -> tuple[FileChange, ...]:
    tokens = iter(_records(raw, b"\0", command))
    changes = []
    destinations = set()
    for status in tokens:
        if len(changes) >= MAX_COMPARISON_FILES:
            raise GitReadLimitError(MAX_COMPARISON_FILES, "files", command=command)
        code = status[:1]
        if code not in _TYPES:
            raise GitOutputParseError("Unknown comparison status", command=command)
        old = None
        if code in (b"R", b"C"):
            if not _SCORE.fullmatch(status) or int(status[1:]) > 100:
                raise GitOutputParseError("Invalid rename/copy score", command=command)
            old = _next(tokens, command)
        elif status != code:
            raise GitOutputParseError("Unexpected comparison status suffix", command=command)
        path = _next(tokens, command)
        if old is not None and old == path:
            raise GitOutputParseError("Rename/copy paths coincide", command=command)
        if path in destinations:
            raise GitOutputParseError("Duplicate comparison destination", command=command)
        destinations.add(path)
        changes.append(FileChange(path=path.decode("utf-8", errors="backslashreplace"),
                                  change_type=_TYPES[code], raw_path=path,
                                  old_path=None if old is None else old.decode("utf-8", errors="backslashreplace"),
                                  raw_old_path=old))
    return tuple(changes)


def _count(value, command):
    if value == b"-":
        return None
    if not _COUNT.fullmatch(value):
        raise GitOutputParseError("Invalid numstat line count", command=command)
    return int(value)


def reconcile_comparison_counts(changes: tuple[FileChange, ...], raw: bytes, *, command=()) -> tuple[ComparedFile, ...]:
    tokens = iter(_records(raw, b"\0", command))
    compared = []
    for change in changes:
        record = _next(tokens, command)
        fields = record.split(b"\t", 2)
        if len(fields) != 3:
            raise GitOutputParseError("Malformed numstat record", command=command)
        additions, deletions = _count(fields[0], command), _count(fields[1], command)
        if (additions is None) != (deletions is None):
            raise GitOutputParseError("Mixed text and binary line counts", command=command)
        old, path = None, fields[2]
        if not path:
            old, path = _next(tokens, command), _next(tokens, command)
        if old != change.raw_old_path or path != change.raw_path:
            raise GitOutputParseError("Name-status/numstat paths or ordering differ", command=command)
        compared.append(ComparedFile(change=change, additions=additions, deletions=deletions))
    if next(tokens, None) is not None:
        raise GitOutputParseError("Extra numstat records", command=command)
    return tuple(compared)
