"""Exact bounded for-each-ref tracking results, with per-pair safe fallback."""
import re
from collections.abc import Mapping, Sequence

from git_visualizer.domain.models.branch import Branch
from git_visualizer.domain.models.commit import is_full_commit_hash
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError

TRACKING_OUTPUT_BYTES = 16 * 1024 * 1024
TRACKING_RECORD_LIMIT = 100_000
TRACKING_ARGUMENTS = [
    "for-each-ref",
    "--format=%(refname)%00%(objectname)%00%(symref)%00%(upstream)%00%(upstream:track)",
    "refs/heads", "refs/remotes",
]
_OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?\Z")
_TRACK = re.compile(rb"\[(?:ahead ([1-9][0-9]*)(?:, behind ([1-9][0-9]*))?|behind ([1-9][0-9]*))\]\Z")


def _counts(track: bytes) -> tuple[int, int] | None:
    if not track:
        return (0, 0)
    match = _TRACK.fullmatch(track)
    if not match:
        # [gone], unavailable graph, unsupported protocol: not equal.
        return None
    ahead, behind, only_behind = match.groups()
    if any(v is not None and len(v) > 18 for v in (ahead, behind, only_behind)):
        return None
    return (int(behind or only_behind or 0), int(ahead or 0))


def proven_tracking(raw: bytes, branches: Sequence[Branch],
                    pairs: Mapping[str, str], *, command=()) -> dict[str, tuple[int, int]]:
    """Only return counts for exact same displayed local/upstream identities.

    Unproven pairs stay missing. Do not equate [gone]/malformed output with 0,
    or use a short upstream's ambiguous same-name ref in a native result.
    """
    if len(raw) > TRACKING_OUTPUT_BYTES or raw.count(b"\n") > TRACKING_RECORD_LIMIT:
        raise GitOutputParseError("Tracking reference output exceeds bound", command=command)
    if raw and not raw.endswith(b"\n"):
        raise GitOutputParseError("Incomplete tracking reference record", command=command)
    rows = {}
    for line in raw.split(b"\n")[:-1]:
        fields = line.split(b"\0")
        if len(fields) != 5:
            raise GitOutputParseError("Invalid tracking reference record", command=command)
        ref, oid, symref, upstream, track = fields
        if (not ref.startswith((b"refs/heads/", b"refs/remotes/")) or not _OID.fullmatch(oid)
                or ref in rows):
            raise GitOutputParseError("Invalid tracking reference identity", command=command)
        rows[ref] = (oid, symref, upstream, track)

    by_ref = {branch.ref_name: branch for branch in branches if branch.is_comparable}
    counts = {}
    for local, upstream in pairs.items():
        local_branch, up_branch = by_ref.get(local), by_ref.get(upstream)
        if (local_branch is None or up_branch is None or local_branch.is_remote
                or not is_full_commit_hash(local_branch.commit_hash)
                or not is_full_commit_hash(up_branch.commit_hash)):
            continue
        local_row = rows.get(local.encode("utf-8"))
        up_row = rows.get(upstream.encode("utf-8"))
        if local_row is None or up_row is None:
            continue
        oid, symref, actual_upstream, track = local_row
        if (symref or up_row[1] or actual_upstream != upstream.encode("utf-8")
                or oid != local_branch.commit_hash.encode("ascii")
                or up_row[0] != up_branch.commit_hash.encode("ascii")):
            continue
        parsed = _counts(track)
        if parsed is not None:
            counts[local] = parsed
    return counts
