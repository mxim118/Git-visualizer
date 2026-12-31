"""LF-protocol parser for git blame --line-porcelain."""
from git_visualizer.localization import tr
from datetime import datetime, timedelta, timezone
from io import BytesIO
import re

from git_visualizer.domain.models.snapshot import BlameLine, MAX_BLAME_LINES, require_oid, validate_snapshot_path
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError, GitReadLimitError

BLAME_OUTPUT_BYTES = 64 * 1024 * 1024
BLAME_TIMEOUT = 120.0
_HEADER = re.compile(rb"([0-9a-f]{40}|[0-9a-f]{64}) ([1-9][0-9]*) ([1-9][0-9]*)(?: ([1-9][0-9]*))?\Z")
_KEY = re.compile(rb"[a-z][a-z0-9-]*\Z")
_TIME = re.compile(rb"-?[0-9]+\Z")
_TZ = re.compile(rb"([+-])([0-9]{2})([0-9]{2})\Z")
_REQUIRED = {b"author", b"author-time", b"author-tz", b"summary"}


def blame_arguments(commit_hash, path):
    require_oid(commit_hash)
    if not isinstance(path, str):
        raise ValueError(tr('Недопустимый путь файла.'))
    try:
        parts=tuple(path.encode("utf-8", errors="strict").split(b"/"))
    except UnicodeError:
        raise ValueError(tr('Путь файла не представим в UTF-8.')) from None
    validate_snapshot_path(parts)
    return ["--literal-pathspecs", "-c", "core.quotePath=false", "blame",
            "--no-textconv", "--line-porcelain", "--encoding=UTF-8", commit_hash, "--", path]


def parse_blame(raw: bytes, *, shallow=False, command=()) -> tuple[BlameLine, ...]:
    def invalid():
        return GitOutputParseError("Invalid or incomplete blame line-porcelain output", command=command)
    if not raw:
        return ()
    if not raw.endswith(b"\n"):
        raise invalid()
    # Do not allocate a list entry for every metadata line of a pathological
    # (but byte-bounded) stream. BytesIO iterates strictly on LF.
    records=iter(BytesIO(raw))
    result=[]
    group_end=0
    for header_line in records:
        if len(result) >= MAX_BLAME_LINES:
            raise GitReadLimitError(MAX_BLAME_LINES, "lines", command=command)
        header=_HEADER.fullmatch(header_line.removesuffix(b"\n"))
        if not header:
            raise invalid()
        try:
            oid=header[1].decode("ascii")
            original, number=int(header[2]), int(header[3])
            if number != len(result)+1 or original <= 0:
                raise invalid()
            if header[4] is not None:
                count=int(header[4])
                if number <= group_end:
                    raise invalid()
                if count > MAX_BLAME_LINES-number+1:
                    raise GitReadLimitError(MAX_BLAME_LINES, "lines", command=command)
                group_end=number+count-1
        except (ValueError, UnicodeError):
            raise invalid() from None
        meta={}
        boundary=False
        content=None
        for metadata_line in records:
            row=metadata_line.removesuffix(b"\n")
            if row.startswith(b"\t"):
                content=row[1:]
                break
            key, sep, value=row.partition(b" ")
            if not _KEY.fullmatch(key):
                raise invalid()
            if key == b"boundary":
                if sep or boundary:
                    raise invalid()
                boundary=True
            elif key in _REQUIRED:
                if not sep or key in meta:
                    raise invalid()
                meta[key]=value
            # Ignore all other porcelain metadata, including quoted filename
            # and previous. None is ever fed back into a Git command.
        if content is None or meta.keys()!=_REQUIRED:
            raise invalid()
        try:
            if not _TIME.fullmatch(meta[b"author-time"]):
                raise invalid()
            tz=_TZ.fullmatch(meta[b"author-tz"])
            if not tz or int(tz[2]) > 23 or int(tz[3]) > 59:
                raise invalid()
            delta=timedelta(hours=int(tz[2]),minutes=int(tz[3]))
            if tz[1]==b"-":
                delta=-delta
            stamp=(datetime(1970,1,1,tzinfo=timezone.utc)
                   + timedelta(seconds=int(meta[b"author-time"]))).astimezone(timezone(delta))
            author=meta[b"author"].decode("utf-8", errors="strict")
            summary=meta[b"summary"].decode("utf-8", errors="strict")
        except (ValueError, UnicodeError, OverflowError):
            raise invalid() from None
        result.append(BlameLine(number=number,source_number=original,oid=oid,author=author,
                                authored_at=stamp,summary=summary,boundary=boundary,shallow=shallow,
                                raw_content=content))
    if group_end > len(result):
        raise invalid()
    return tuple(result)
