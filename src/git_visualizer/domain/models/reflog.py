"""HEAD reflog records; the raw triple, not its ordinal, identifies a page anchor."""
from git_visualizer.localization import tr

from dataclasses import dataclass
from datetime import datetime

from .commit import is_full_commit_hash


@dataclass(frozen=True, kw_only=True)
class ReflogEntry:
    oid: str
    selector: str
    subject: str
    timestamp: datetime | None


def validate_recovery_target(name: str, oid: str) -> None:
    if not is_full_commit_hash(oid):
        raise ValueError(tr('Требуется полный OID коммита.'))
    if not name or len(name.encode("utf-8")) > 255:
        raise ValueError(tr('Имя ветки должно занимать от 1 до 255 байт UTF-8.'))
    reserved = {"@", "HEAD", "FETCH_HEAD", "ORIG_HEAD", "MERGE_HEAD", "REBASE_HEAD",
                "CHERRY_PICK_HEAD", "REVERT_HEAD", "BISECT_HEAD", "AUTO_MERGE",
                "MERGE_AUTOSTASH", "BISECT_EXPECTED_REV"}
    if (name.upper() in reserved or name.lower().startswith("refs/") or
            name.startswith("-") or "@{" in name or "\0" in name or name != name.strip()):
        raise ValueError(tr('Недопустимое имя для новой локальной ветки.'))
