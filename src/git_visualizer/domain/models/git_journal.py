"""Safe immutable journal records and one bounded process-local ring.

No process arguments/streams, paths, exceptions, or environment are retained.
The task context is captured independently of the Git command.
"""
from git_visualizer.localization import tr
from collections import deque
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import datetime
from enum import Enum
from threading import Lock


JOURNAL_CAPACITY = 500
JOURNAL_PAGE_SIZE = 100


class GitCommandSource(Enum):
    MANUAL = "manual"
    BACKGROUND = "background"


class GitCommandOutcome(Enum):
    EXIT = "exit"
    NOT_STARTED = "not_started"
    TIMEOUT = "timeout"
    OUTPUT_LIMIT = "output_limit"


@dataclass(frozen=True)
class GitScopeId:
    owner: int
    generation: int
    request: int

    @property
    def tab_key(self) -> tuple[int, int]:
        return self.owner, self.generation

    @property
    def display(self) -> str:
        return f"{self.owner}:{self.generation}:{self.request}"


def safe_repository_name(name: str | None) -> str | None:
    if name is None:
        return None
    # This is only the actual repository display name, supplied at adoption.
    # Never derive it from a command's cwd/URL or expose a path-like value.
    if (type(name) is not str or not name.strip() or len(name) > 100
            or name in (".", "..") or not all(c.isalnum() or c in " ._-()[]" for c in name)):
        return tr('Репозиторий')
    return name


@dataclass(frozen=True)
class GitCommandContext:
    source: GitCommandSource = GitCommandSource.MANUAL
    scope: GitScopeId | None = None
    repository_name: str | None = None

    def __post_init__(self):
        if not isinstance(self.source, GitCommandSource):
            object.__setattr__(self, 'source', GitCommandSource.MANUAL)
        scope = self.scope
        if scope is not None and (not isinstance(scope, GitScopeId) or
                any(type(value) is not int or value < 0 for value in (scope.owner, scope.generation, scope.request))):
            object.__setattr__(self, 'scope', None)
        object.__setattr__(self, "repository_name", safe_repository_name(self.repository_name))


_CONTEXT: ContextVar[GitCommandContext] = ContextVar("git_command_context", default=GitCommandContext())


def current_git_context() -> GitCommandContext:
    return _CONTEXT.get()


@contextmanager
def git_command_context(context: GitCommandContext):
    token = _CONTEXT.set(context)
    try:
        yield
    finally:
        _CONTEXT.reset(token)


@dataclass(frozen=True)
class SafeGitOperation:
    type_name: str
    display: str


@dataclass(frozen=True)
class GitJournalEntry:
    completed_at: datetime
    duration_ms: int
    context: GitCommandContext
    operation: SafeGitOperation
    outcome: GitCommandOutcome
    exit_code: int | None
    error_kind: str | None


class GitCommandJournal:
    def __init__(self):
        self._rows: deque[GitJournalEntry] = deque(maxlen=JOURNAL_CAPACITY)
        self._lock = Lock()
        self._revision = 0

    def append(self, entry: GitJournalEntry) -> None:
        with self._lock:
            self._rows.append(entry)
            self._revision += 1

    def snapshot(self) -> tuple[int, tuple[GitJournalEntry, ...]]:
        with self._lock:
            return self._revision, tuple(reversed(self._rows))

    def snapshot_after(self, revision: int) -> tuple[int, tuple[GitJournalEntry, ...]] | None:
        """Avoid copying the ring on idle UI timer ticks."""
        with self._lock:
            if revision == self._revision:
                return None
            return self._revision, tuple(reversed(self._rows))

    def clear(self) -> None:
        with self._lock:
            self._rows.clear()
            self._revision += 1
