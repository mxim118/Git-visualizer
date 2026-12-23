"""NUL-delimited reflog protocol. Never use a display selector as a revision."""

import re
from collections.abc import Sequence
from datetime import datetime, timedelta, timezone

from git_visualizer.domain.models.commit import is_full_commit_hash
from git_visualizer.domain.models.reflog import ReflogEntry
from .git_errors import GitOutputParseError


def read_arguments(skip: int, limit: int) -> list[str]:
    if type(skip) is not int or type(limit) is not int or skip < 0 or not 1 <= limit <= 101:
        raise ValueError("Invalid reflog page bounds")
    return ["log", "-g", "--date=raw", f"--skip={skip}", f"--max-count={limit}",
            "-z", "--format=%H%x00%gD%x00%gs", "HEAD", "--"]


def parse_reflog(output: str, command: Sequence[str] = ()) -> tuple[ReflogEntry, ...]:
    if not output:
        return ()
    fields = output.split("\0")
    if fields.pop() != "" or len(fields) % 3:
        raise GitOutputParseError("Incomplete reflog record", command=command)
    rows = []
    for oid, selector, subject in zip(*[iter(fields)] * 3, strict=True):
        if not is_full_commit_hash(oid) or not selector:
            raise GitOutputParseError("Invalid reflog record", command=command)
        stamp = None
        match = re.search(r"@\{(-?\d+) ([+-])(\d{2})(\d{2})\}$", selector)
        if match:
            epoch, sign, hour, minute = match.groups()
            if int(hour) < 24 and int(minute) < 60:
                try:
                    offset = timedelta(hours=int(hour), minutes=int(minute))
                    zone = timezone(offset if sign == "+" else -offset)
                    stamp = datetime.fromtimestamp(int(epoch), zone)
                except (ValueError, OverflowError, OSError):
                    pass  # Keep the original selector, not a guessed date.
        rows.append(ReflogEntry(oid=oid, selector=selector, subject=subject, timestamp=stamp))
    return tuple(rows)
