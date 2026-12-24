"""Read-only objects from an immutable repository snapshot."""
from dataclasses import dataclass
import re

TREE_LEVEL_LIMIT = 10_000
TREE_DISPLAY_PAGE = 200
OBJECT_TIMEOUT = 30.0
MAX_BLOB_BYTES = 2 * 1024 * 1024
_OID = re.compile(r"(?:[0-9a-f]{40}|[0-9a-f]{64})\Z")


def require_oid(oid: str) -> None:
    if not isinstance(oid, str) or not _OID.fullmatch(oid):
        raise ValueError("Требуется полный OID объекта.")


@dataclass(frozen=True, kw_only=True)
class TreeEntry:
    name: str
    raw_name: bytes
    mode: str
    type: str
    oid: str
    size: int | None
    addressable: bool = True

    @property
    def is_directory(self) -> bool:
        return self.mode == "040000"

    @property
    def is_file(self) -> bool:
        return self.mode in ("100644", "100755")

    @property
    def is_link(self) -> bool:
        return self.mode == "120000"

    @property
    def is_gitlink(self) -> bool:
        return self.mode == "160000"
