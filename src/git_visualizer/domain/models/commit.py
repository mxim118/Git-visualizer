"""Модель коммита."""

import re
from dataclasses import dataclass
from datetime import datetime


def is_full_commit_hash(value: str) -> bool:
    """Проверяет полный идентификатор объекта SHA-1 или SHA-256 из истории."""
    return re.fullmatch(r"[0-9a-f]{40}|[0-9a-f]{64}", value) is not None


@dataclass(frozen=True, kw_only=True)
class Commit:
    """Коммит истории.

    ``parent_hashes`` — кортеж: пустой у root-коммита, один hash у обычного,
    два и более у merge-коммита; порядок как в Git (первый родитель — первым).

    Даты рекомендуется хранить с часовым поясом (aware datetime): Git сохраняет смещение.

    ``refs`` — refs, указывающие на этот коммит: ``HEAD`` и **полные** имена
    (``refs/heads/main``, ``refs/remotes/origin/main``, ``refs/tags/v1``). Префикс
    отличает локальную ветку от remote-tracking ветки и тега; короткое имя для
    показа получает Presentation. Порядок — как выдал Git.
    """

    hash: str
    short_hash: str
    parent_hashes: tuple[str, ...]
    author_name: str
    author_email: str
    authored_at: datetime
    committer_name: str
    committer_email: str
    committed_at: datetime
    subject: str
    body: str
    refs: tuple[str, ...] = ()

    @property
    def is_root(self) -> bool:
        return not self.parent_hashes

    @property
    def is_merge(self) -> bool:
        return len(self.parent_hashes) > 1
