"""Safe, persistence-ready evidence for explicit per-worktree Fetch consent."""
from dataclasses import dataclass, replace
from enum import Enum
import re

from git_visualizer.domain.models.favorite_repository import FavoriteRepository
from git_visualizer.domain.models.lease import valid_ref_part
from git_visualizer.domain.models.repository_location import RepositoryLocation


FETCH_INTERVALS = (5, 15, 30, 60)
DEFAULT_FETCH_INTERVAL = 15
_DIGEST = re.compile(r"[0-9a-f]{64}")


def valid_fetch_remote(name):
    return (isinstance(name, str) and valid_ref_part(name)
            and not name.startswith("-") and name != "HEAD")


class AutoFetchOutcome(Enum):
    SUCCESS = "success"
    DEFERRED = "deferred"
    RECONFIRM = "reconfirm"
    TIMEOUT = "timeout"
    AUTH = "auth"
    NETWORK = "network"
    ERROR = "error"


@dataclass(frozen=True, kw_only=True)
class AutoFetchEvidence:
    remote: str
    fingerprint: str
    transport: str


@dataclass(frozen=True, kw_only=True)
class AutoFetchConsent:
    location: RepositoryLocation
    remote: str
    fingerprint: str
    interval: int = DEFAULT_FETCH_INTERVAL
    paused: AutoFetchOutcome | None = None

    def matches(self, location: RepositoryLocation):
        return self.location == location

    def pause(self, reason):
        return replace(self, paused=reason)

    def encode(self):
        return {
            "identity": FavoriteRepository.from_location(self.location).encode(),
            "remote": self.remote,
            "fingerprint": self.fingerprint,
            "interval": self.interval,
            "paused": self.paused.value if self.paused is not None else None,
        }

    @classmethod
    def decode(cls, value):
        if not isinstance(value, dict):
            return None
        identity = FavoriteRepository.decode(value.get("identity"))
        remote, digest, interval = value.get("remote"), value.get("fingerprint"), value.get("interval")
        if (identity is None or identity.location is None or not valid_fetch_remote(remote)
                or not isinstance(digest, str) or not _DIGEST.fullmatch(digest)
                or type(interval) is not int or interval not in FETCH_INTERVALS):
            return None
        try:
            paused = AutoFetchOutcome(value["paused"]) if value.get("paused") is not None else None
        except ValueError:
            return None
        if paused in (AutoFetchOutcome.DEFERRED, AutoFetchOutcome.SUCCESS):
            return None
        return cls(location=identity.location, remote=remote, fingerprint=digest,
                   interval=interval, paused=paused)


@dataclass(frozen=True, kw_only=True)
class AutoFetchResult:
    outcome: AutoFetchOutcome
    attempted: bool = False
    refs_changed: bool | None = None
