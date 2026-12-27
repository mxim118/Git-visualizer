"""Immutable gitlink list, checked child and confirmed local checkout evidence."""
from dataclasses import dataclass
from enum import Enum

from git_visualizer.domain.models.repository_location import RepositoryLocation


class SubmoduleRefusal(ValueError):
    """Fixed, user-visible refusal; no raw config or process output."""


class SubmoduleState(Enum):
    UNKNOWN = "Не проверено"
    UNINITIALIZED = "Не инициализирован"
    MATCH = "Совпадает с индексом"
    DIFFERENT = "Другой OID"
    DIRTY = "Локально грязный"
    UNAVAILABLE = "Недоступен"
    CONFLICT = "Конфликт / нет stage 0"


@dataclass(frozen=True, kw_only=True)
class GitlinkEntry:
    raw_path: bytes
    path: str
    name: str | None
    head_oid: str | None
    index_oid: str | None
    unmerged: bool
    addressable: bool


@dataclass(frozen=True, kw_only=True)
class SubmoduleSnapshot:
    source: RepositoryLocation
    entries: tuple[GitlinkEntry, ...]
    parent_head: str | None
    evidence: str
    index_digest: str
    parent_proof: str
    mapping_proof: str | None
    warning: str | None = None


@dataclass(frozen=True, kw_only=True)
class SubmoduleDetail:
    entry: GitlinkEntry
    state: SubmoduleState
    location: RepositoryLocation | None = None
    oid: str | None = None
    branch: str | None = None
    reason: str | None = None
    plan: "SubmoduleCheckoutPlan | None" = None


@dataclass(frozen=True, kw_only=True)
class SubmoduleCheckoutPlan:
    snapshot: SubmoduleSnapshot
    entry: GitlinkEntry
    child: RepositoryLocation
    old_oid: str
    branch: str | None
    target_oid: str
    proof: str
    refs_digest: str
    config_digest: str
    raw_head: str
    raw_index: str | None
    clean_digest: str
    tracked_paths: tuple[str, ...]
