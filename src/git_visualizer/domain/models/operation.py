"""Модель незавершённой Git-операции (FR-GITOPS-01, решение 79).

Модель лежит в Domain: её возвращает инфраструктурный порт, а Application
проверяет переходы состояния. Qt и subprocess здесь не используются.
``GitOperationState`` описывает только обнаруженное состояние; отсутствие
операции представляется значением ``None``, а не отдельным видом, чтобы не
расширять подтверждённый перечень ``GitOperationKind``.
"""

from dataclasses import dataclass, field
from enum import Enum

from git_visualizer.domain.models.bisect import BisectState


class GitOperationKind(Enum):
    """Тип обнаруженной незавершённой операции.

    ``UNSUPPORTED`` — операция, которой приложение не управляет (git am, внешний интерактивный Rebase,
    внешний или неподтверждённый Bisect, внешняя последовательность ``sequencer``); ``UNKNOWN`` — маркеры
    противоречат друг другу или состояние нельзя определить однозначно.
    Оба вида блокируют действия записи и не предлагают Continue/Skip/Abort.
    """

    REBASE = "rebase"
    BISECT = "bisect"
    MERGE = "merge"
    REVERT = "revert"
    CHERRY_PICK = "cherry-pick"
    UNSUPPORTED = "unsupported"
    UNKNOWN = "unknown"


# Безопасные машинные причины недоступности действия или неподдерживаемого
# состояния. Пользовательский русский текст строит Presentation
# (``presentation.operation_texts``), поэтому Domain не содержит UI-строк.
REASON_UNMERGED_CONFLICTS = "unmerged-conflicts"
REASON_NO_STAGED_CHANGES = "no-staged-changes"
REASON_SEQUENCER = "sequencer-in-progress"
REASON_REBASE = "rebase-in-progress"
REASON_AM = "am-in-progress"
REASON_UNSTAGED_TRACKED = "unstaged-tracked"
REASON_STEP_CHANGED = "step-changed"
REASON_BISECT = "bisect-in-progress"
REASON_AMBIGUOUS_MARKERS = "ambiguous-markers"
REASON_NOT_ACTIVE = "no-supported-operation"
REASON_NOT_ALLOWED = "action-not-allowed"
REASON_GROUP_SKIP = "replay-group-skip"
REASON_FIXUP_MESSAGE = "replay-fixup-message"


@dataclass(frozen=True, kw_only=True)
class RebaseStep:
    """Immutable identity of the on-disk step; detached HEAD is normal here."""

    backend: str
    branch: str
    onto: str
    original_head: str
    commit: str
    number: int | None = None
    total: int | None = None
    owned_plan: str | None = field(default=None, repr=False)
    group_anchor: str | None = None
    group_size: int = 1
    group_action: str | None = None
    continue_block_reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class GitOperationState:
    """Текущее состояние незавершённой Git-операции.

    * ``kind`` — обнаруженный тип операции;
    * ``conflicted_paths`` — пути текущих unmerged-записей (порядок Git);
    * ``can_continue``/``can_abort``/``can_skip`` — фактические возможности,
      рассчитанные Application по свежему status и типу операции;
    * ``reason`` — безопасная машинная причина, если действие недоступно или
      состояние неподдерживаемое (см. ``REASON_*``).

    Модель неизменяема: обновление состояния всегда создаёт новый экземпляр.
    """

    kind: GitOperationKind
    rebase: RebaseStep | None = None
    bisect: BisectState | None = None
    conflicted_paths: tuple[str, ...] = ()
    can_continue: bool = False
    can_abort: bool = False
    can_skip: bool = False
    reason: str | None = None

    @property
    def is_supported(self) -> bool:
        """``True`` для операций, которыми управляет приложение."""
        if self.kind is GitOperationKind.REBASE:
            return self.rebase is not None
        if self.kind is GitOperationKind.BISECT:
            return self.bisect is not None
        return self.kind in (
            GitOperationKind.MERGE,
            GitOperationKind.REVERT,
            GitOperationKind.CHERRY_PICK,
        )
