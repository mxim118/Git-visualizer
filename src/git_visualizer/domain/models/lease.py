"""Explicit immutable source and expectation; no selector can replace either OID."""
from git_visualizer.localization import tr

from dataclasses import dataclass
from enum import Enum

from .commit import is_full_commit_hash


class LeasePushOutcome(Enum):
    UPDATED = "updated"
    UP_TO_DATE = "up-to-date"


def valid_ref_part(name):
    return (isinstance(name, str) and bool(name) and not name.startswith("-")
            and not name.endswith(".") and ".." not in name and "@{" not in name and "\ufffd" not in name
            and not any(ord(c)<33 or ord(c)==127 or c in "~^:?*[\\\\" for c in name)
            and all(part and not part.startswith(".") and not part.endswith(".lock") for part in name.split("/")))


def validate_lease(remote, branch, source_oid, expected_oid):
    if (not valid_ref_part(remote) or not valid_ref_part(branch)
            or not all(isinstance(s,str) and is_full_commit_hash(s) for s in (source_oid,expected_oid))):
        raise ValueError(tr('Недопустимый remote, имя ветки или полный OID.'))


@dataclass(frozen=True, kw_only=True)
class LeasePreview:
    current: str
    remote: str
    branch: str
    source_oid: str
    expected_oid: str
    config_id: str  # destination/config change marker; never display or log URLs.
