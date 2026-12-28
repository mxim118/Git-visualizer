"""Сценарии незавершённых Git-операций (FR-GITOPS-01–04, решения 79 и 93).

Узкий сервис Application: читает состояние операции и конфликтующие записи,
отмечает разрешённые пути, продолжает, пропускает и отменяет поддерживаемые
Merge/Revert/Cherry-pick и обычный остановленный Rebase. Возможности Continue/Skip/Abort рассчитываются здесь
по свежему ``git status``, а не в Presentation. Все Git-вызовы идут через
``GitRepositoryPort``; второй runner, parser или operation framework не
создаются.

Границы:
- ``UNSUPPORTED`` (интерактивный Rebase, am, Bisect, ``sequencer``) и ``UNKNOWN`` блокируют записи,
  но не предлагают Continue/Skip/Abort;
- отметка разрешённым допустима только для пути из актуального списка unmerged;
- после Continue/Skip/Abort перечитываются состояние и status; новый конфликт
  следующего шага Rebase отличается от отказа и от окончания переноса.
"""

from dataclasses import dataclass, field, replace

from git_visualizer.application.errors import (
    ConflictPathNotUnmergedError,
    OperationIncompleteError,
    OperationNotAvailableError,
    OperationWriteBlockedError,
)
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.domain.models import ChangedFile, Repository
from git_visualizer.domain.models.discard import DiscardState
from git_visualizer.domain.models.bisect import BisectState
from git_visualizer.domain.models.manual_write import ManualWriteEvidence
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitError
from git_visualizer.domain.models.operation import (
    REASON_NO_STAGED_CHANGES,
    REASON_NOT_ACTIVE,
    REASON_STEP_CHANGED,
    REASON_UNSTAGED_TRACKED,
    REASON_NOT_ALLOWED,
    REASON_GROUP_SKIP,
    REASON_UNMERGED_CONFLICTS,
    GitOperationKind,
    GitOperationState,
)

# Таймаут операций состояния/конфликтов и Continue/Skip/Abort (ТЗ 0.4.0 §54).
DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True, kw_only=True)
class GitOperationSnapshot:
    """Согласованный снимок status и состояния операции для Presentation.

    ``changes`` — полный список ``ChangedFile``; ``state`` — рассчитанное
    состояние с возможностями или ``None``, если операции нет.
    """

    changes: tuple[ChangedFile, ...]
    state: GitOperationState | None
    # Only for a stopped rebase: exact displayed tracked inputs to the confirmation.
    evidence: DiscardState | None = None
    head: str | None = None
    manual_evidence: ManualWriteEvidence | None = field(default=None, compare=False, repr=False)
    owned_evidence: ManualWriteEvidence | None = field(default=None, repr=False)


@dataclass(frozen=True, kw_only=True)
class ConflictResolutionResult:
    """Итог отметки конфликтного пути.

    ``resolved=True`` только если Git после команды действительно больше не
    сообщает путь как unmerged. ``snapshot`` — перечитанные status и состояние,
    которые Presentation применяет вместо собственного вычисления.
    """

    path: str
    resolved: bool
    snapshot: GitOperationSnapshot


class GitOperationService:
    """Читает состояние операции и выполняет разрешённые действия с ней."""

    def __init__(
        self,
        git_repository_factory: GitRepositoryFactory,
        *,
        timeout: float = DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS,
    ) -> None:
        if timeout <= 0:
            raise ValueError(f"Operation timeout must be positive, got {timeout}")
        self._git_repository_factory = git_repository_factory
        self._timeout = timeout

    @property
    def timeout(self) -> float:
        return self._timeout

    def has_operation_markers(self, repository: Repository) -> bool:
        return self._git_repository_factory(repository.path).has_operation_markers()

    def get_snapshot(
        self, repository: Repository, *, known_changes: tuple[ChangedFile, ...] | None = None,
        include_manual_evidence: bool = False,
    ) -> GitOperationSnapshot:
        """Читает status и состояние операции, рассчитывает возможности.

        Сначала определяются markers, затем читается
        полный status: список unmerged-записей и наличие staged changes влияют
        на Continue/Skip. Возможности не хранятся в Git metadata — они каждый
        раз выводятся из фактического состояния. Свежий status частичной
        индексации можно переиспользовать, если Git-операция не обнаружена.
        """
        git = self._git_repository_factory(repository.path)
        state, changes = git.get_operation_state_and_changes(
            timeout=self._timeout, known_changes=known_changes
        )
        evidence = None
        owned_evidence = None
        head = None
        tracked = None
        if state is not None and state.kind is GitOperationKind.REBASE:
            tracked = tuple(change for change in changes if not change.is_untracked)
            if any("\ufffd" in p for change in tracked for p in (change.path, change.old_path or "")):
                # The runner cannot round-trip this path with certainty.
                state = GitOperationState(kind=GitOperationKind.UNKNOWN, reason=REASON_NOT_ALLOWED)
            else:
                if state.rebase.owned_plan:
                    # Do not stream arbitrary private or large conflict files.
                    # Use the bounded exact index/path proof already used by the foreground gate.
                    try:
                        owned_evidence = git.manual_write_evidence(tracked, active=True)
                    except (GitError, OSError, ValueError):
                        pass
                    if owned_evidence is None or owned_evidence.worktree is None:
                        state = GitOperationState(kind=GitOperationKind.UNKNOWN, reason=REASON_NOT_ALLOWED)
                else:
                    evidence = git.get_discard_state(tracked) if tracked else None
                head = evidence.head if evidence else git.get_head_commit()
                branch = evidence.branch if evidence else git.get_current_branch()
                if not head or branch is not None:
                    state = GitOperationState(kind=GitOperationKind.UNKNOWN, reason=REASON_NOT_ALLOWED)
        manual = None
        if include_manual_evidence:
            if owned_evidence is not None and tracked == changes:
                # The two evidence fields serve different consumers but
                # their inputs in this same fresh snapshot are identical.
                # Separate late/pre-write snapshots still recompute both.
                manual = owned_evidence
            else:
                try:
                    manual = git.manual_write_evidence(changes, active=state is not None)
                except (AttributeError, GitError, OSError, ValueError):
                    pass
        return GitOperationSnapshot(changes=changes, state=self._with_capabilities(state, changes),
                                    evidence=evidence, head=head, manual_evidence=manual, owned_evidence=owned_evidence)

    def ensure_writes_allowed(self, repository: Repository) -> None:
        """Проверяет отсутствие операции непосредственно перед записью.

        Вызывается в фоновом worker внутри общего ключа
        ``changes-operation:<session>``. Любая обнаруженная операция —
        поддерживаемая, ``UNSUPPORTED`` или ``UNKNOWN`` — блокирует запись.

        :raises OperationWriteBlockedError: операция не завершена.
        """
        git = self._git_repository_factory(repository.path)
        state = git.get_operation_state(timeout=self._timeout)
        if state is not None:
            raise OperationWriteBlockedError(state)

    def preview_bisect(self, repository: Repository, bounds):
        good, bad = bounds
        return self._git_repository_factory(repository.path).preview_bisect(good, bad, timeout=30)

    def start_bisect(self, repository: Repository, preview):
        return self._git_repository_factory(repository.path).start_bisect(preview, timeout=self._timeout)

    def mark_bisect(self, repository: Repository, mark, expected):
        if not isinstance(expected, BisectState) or not expected.can_mark:
            raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
        # Unlike generic operations, the Bisect port independently proves the
        # exact confirmed receipt/state, all paths and clean status before
        # mutation, then repeats the late/after-child guards. A display
        # snapshot here would be another copy of that initial proof, not an
        # independent control boundary or a write permit.
        return self._git_repository_factory(repository.path).mark_bisect(mark, expected, timeout=self._timeout)

    def finish_bisect(self, repository: Repository, expected):
        if not isinstance(expected, BisectState) or not expected.can_finish:
            raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
        return self._git_repository_factory(repository.path).finish_bisect(expected, timeout=self._timeout)

    def read_conflict_stages(self, repository, path, *, expected_kind, expected_location=None):
        git = self._git_repository_factory(repository.path)
        document = git.read_conflict_stages(path, timeout=self._timeout)
        if document.kind != expected_kind or (expected_location and document.location != expected_location):
            raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
        return document

    def save_resolution(self, repository, document, text, *, is_current):
        return self._git_repository_factory(repository.path).save_resolution(
            document, text, timeout=self._timeout, is_current=is_current)

    def mark_resolved(
        self, repository: Repository, path: str, *, expected_snapshot: GitOperationSnapshot | None = None,
        editor_document=None
    ) -> ConflictResolutionResult:
        """Отмечает разрешённым ровно один конфликтный путь.

        Путь обязан присутствовать в свежем списке unmerged-записей. Для
        rename/delete индексируется путь unmerged-записи, а второй путь виден
        в интерфейсе. При rename/rename каждый путь отмечается отдельно. После ``git add -A --``
        status и состояние перечитываются, а ``resolved`` отражает фактический
        вывод Git, а не код возврата.

        :raises OperationNotAvailableError: операции нет или она неподдерживаемая.
        :raises ConflictPathNotUnmergedError: путь не является конфликтным.
        :raises GitError: Git отказал.
        """
        git = self._git_repository_factory(repository.path)
        fresh = self.get_snapshot(repository)
        state = fresh.state
        if state is None or not state.is_supported or state.kind is GitOperationKind.BISECT:
            raise OperationNotAvailableError(
                reason=state.reason if state is not None else REASON_NOT_ACTIVE
            )
        if state.rebase and expected_snapshot is None:
            raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
        if expected_snapshot is not None and (expected_snapshot.state is None
                or state.rebase != expected_snapshot.state.rebase or fresh.head != expected_snapshot.head):
            raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
        changes = fresh.changes
        entry = next(
            (
                change
                for change in changes
                if change.is_conflicted and change.path == path
            ),
            None,
        )
        if entry is None:
            raise ConflictPathNotUnmergedError(path)

        # В индекс добавляется путь самой unmerged-записи. Для rename/delete это
        # новый путь: Git снимает конфликт, хотя старый путь уже отсутствует в
        # index (передавать его в argv нельзя — pathspec не совпал бы). Старый
        # путь сохранён в ``ChangedFile.old_path`` только для отображения.
        options = {}
        if editor_document is not None:
            def check_editor():
                if git.read_conflict_stages(path, timeout=self._timeout) != editor_document:
                    raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
            options["editor_check"] = check_editor
        if state.rebase and state.rebase.owned_plan:
            def check():
                if self.get_snapshot(repository) != fresh:
                    raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
            options["pre_write_check"] = check
        git.stage_conflict_paths(paths=(entry.path,), timeout=self._timeout, **options)

        snapshot = self.get_snapshot(repository, include_manual_evidence=True)
        resolved = not any(
            change.is_conflicted and change.path == path
            for change in snapshot.changes
        )
        if editor_document is not None and resolved:
            resolved = not git.has_conflict_stages(path, timeout=self._timeout)
        return ConflictResolutionResult(
            path=path, resolved=resolved, snapshot=snapshot
        )

    def continue_operation(
        self, repository: Repository, *, expected_kind: GitOperationKind | None = None,
        expected_snapshot: GitOperationSnapshot | None = None,
    ) -> GitOperationSnapshot:
        """Продолжает поддерживаемую операцию после разрешения конфликтов.

        Continue разрешён только при отсутствии unmerged paths; для
        Cherry-pick/Revert дополнительно нужны staged changes, иначе Git создал
        бы пустой коммит (для Merge merge-коммит допустим и без изменений).

        :raises OperationNotAvailableError: действие недоступно.
        :raises OperationIncompleteError: Git завершился, но marker остался.
        :raises GitError: Git отказал (конфликты, hook, identity).
        """
        state = self._require_active_operation(repository, expected_kind, expected_snapshot)
        if not state.can_continue:
            raise OperationNotAvailableError(
                reason=state.reason or REASON_NOT_ALLOWED
            )
        git = self._git_repository_factory(repository.path)
        check = self._late_owned_check(repository, state, expected_kind, expected_snapshot)
        return self._advance(repository, state, git.continue_operation, pre_write_check=check)

    def skip_operation(
        self, repository: Repository, *, expected_kind: GitOperationKind | None = None,
        expected_snapshot: GitOperationSnapshot | None = None,
    ) -> GitOperationSnapshot:
        """Пропускает текущий шаг Cherry-pick/Revert/Rebase.

        :raises OperationNotAvailableError: Skip недоступен (в том числе Merge).
        :raises OperationIncompleteError: Git завершился, но marker остался.
        :raises GitError: Git отказал.
        """
        state = self._require_active_operation(repository, expected_kind, expected_snapshot)
        if not state.can_skip:
            raise OperationNotAvailableError(reason=REASON_GROUP_SKIP if state.rebase and state.rebase.group_size > 1 else REASON_NOT_ALLOWED)
        git = self._git_repository_factory(repository.path)
        check = self._late_owned_check(repository, state, expected_kind, expected_snapshot)
        return self._advance(repository, state, git.skip_operation, pre_write_check=check)

    def abort_operation(
        self, repository: Repository, *, expected_kind: GitOperationKind | None = None,
        expected_snapshot: GitOperationSnapshot | None = None,
    ) -> GitOperationSnapshot:
        """Отменяет операцию её штатной Git-командой.

        :raises OperationNotAvailableError: Abort недоступен.
        :raises OperationIncompleteError: Git завершился, но marker остался.
        :raises GitError: Git отказал.
        """
        state = self._require_active_operation(repository, expected_kind, expected_snapshot)
        if not state.can_abort:
            raise OperationNotAvailableError(reason=REASON_NOT_ALLOWED)
        git = self._git_repository_factory(repository.path)
        check = self._late_owned_check(repository, state, expected_kind, expected_snapshot)
        options = {"pre_write_check": check} if check is not None else {}
        git.abort_operation(kind=state.kind, timeout=self._timeout, **options)
        return self._completed_snapshot(repository, state)

    def _require_active_operation(
        self, repository: Repository, expected_kind: GitOperationKind | None,
        expected_snapshot: GitOperationSnapshot | None,
    ) -> GitOperationState:
        live = self.get_snapshot(repository)
        if expected_snapshot is not None and expected_snapshot != live:
            raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
        state = live.state
        if state is None or not state.is_supported or state.kind is GitOperationKind.BISECT:
            raise OperationNotAvailableError(
                reason=state.reason if state is not None else REASON_NOT_ACTIVE
            )
        if state.rebase and expected_snapshot is None:
            raise OperationNotAvailableError(reason=REASON_STEP_CHANGED)
        if expected_kind is not None and state.kind is not expected_kind:
            raise OperationNotAvailableError(reason=REASON_NOT_ALLOWED)
        return state

    def _late_owned_check(self, repository, state, expected_kind, expected_snapshot):
        if state.rebase and state.rebase.owned_plan:
            return lambda: self._require_active_operation(repository, expected_kind, expected_snapshot)
        return None

    def _snapshot_after_advance(self, repository, state):
        if state is not None and state.rebase and state.rebase.owned_plan:
            # Even when the last marker disappeared, reconciliation of an
            # admitted protected replay is not a new native-trust boundary.
            view = self._git_repository_factory(repository.path).local_refresh_view()
            result = GitOperationService(lambda _path: view, timeout=self._timeout).get_snapshot(
                repository, include_manual_evidence=True)
            view.finish_local_refresh()
            return result
        return self.get_snapshot(repository, include_manual_evidence=True)

    def _advance(self, repository: Repository, state: GitOperationState, command, *, pre_write_check=None) -> GitOperationSnapshot:
        """A nonzero rebase can mean the next commit stopped, not that this step failed."""
        try:
            options = {"pre_write_check": pre_write_check} if pre_write_check is not None else {}
            command(kind=state.kind, timeout=self._timeout, **options)
        except GitCommandError as error:
            if state.rebase is None or error.returncode != 1:
                raise
            after = self._snapshot_after_advance(repository, state)
            if not self._next_conflict(state, after):
                raise
            return after
        after = self._snapshot_after_advance(repository, state)
        if after.state is not None and not self._next_conflict(state, after):
            raise OperationIncompleteError(after.state)
        return after

    @staticmethod
    def _next_conflict(before: GitOperationState, after: GitOperationSnapshot) -> bool:
        first = before.rebase
        nxt = after.state.rebase if after.state is not None else None
        if first is None or nxt is None or not after.state.conflicted_paths:
            return False
        if (first.backend, first.branch, first.onto, first.original_head, first.owned_plan) != (
                nxt.backend, nxt.branch, nxt.onto, nxt.original_head, nxt.owned_plan):
            return False
        if first.number is not None or nxt.number is not None:
            return (first.number is not None and nxt.number is not None
                    and first.total == nxt.total and nxt.number > first.number)
        return nxt.commit != first.commit

    def _completed_snapshot(self, repository: Repository, state=None) -> GitOperationSnapshot:
        """Перечитывает состояние после команды и проверяет завершение."""
        snapshot = self._snapshot_after_advance(repository, state)
        if snapshot.state is not None:
            raise OperationIncompleteError(snapshot.state)
        return snapshot

    @staticmethod
    def _with_capabilities(
        state: GitOperationState | None,
        changes: tuple[ChangedFile, ...],
    ) -> GitOperationState | None:
        """Рассчитывает Continue/Skip/Abort по типу операции и свежему status."""
        if state is None:
            return None
        conflicted_paths = tuple(
            change.path for change in changes if change.is_conflicted
        )
        if not state.is_supported:
            return replace(
                state,
                conflicted_paths=conflicted_paths,
                can_continue=False,
                can_abort=False,
                can_skip=False,
            )

        if state.kind is GitOperationKind.BISECT:
            bisect = state.bisect
            if bisect is not None and changes and bisect.reason is None:
                bisect = replace(bisect, reason="dirty")
            return replace(state, bisect=bisect, conflicted_paths=conflicted_paths,
                           can_continue=False, can_abort=False, can_skip=False)

        has_conflicts = bool(conflicted_paths)
        if state.kind is GitOperationKind.MERGE:
            can_continue = not has_conflicts
            return replace(
                state,
                conflicted_paths=conflicted_paths,
                can_continue=can_continue,
                can_abort=True,
                can_skip=False,
                reason=None if can_continue else REASON_UNMERGED_CONFLICTS,
            )

        # Cherry-pick/Revert: пустой результат (нет staged changes) не должен
        # превращаться в пустой коммит; такой шаг завершается через Skip.
        has_staged_changes = any(change.is_staged for change in changes)
        dirty_tracked = state.kind is GitOperationKind.REBASE and any(
            c.is_unstaged and not c.is_untracked for c in changes
        )
        group_block = state.rebase.continue_block_reason if state.rebase else None
        can_continue = not has_conflicts and has_staged_changes and not dirty_tracked and not group_block
        if group_block:
            reason = group_block
        elif can_continue:
            reason = None
        elif has_conflicts:
            reason = REASON_UNMERGED_CONFLICTS
        elif dirty_tracked:
            reason = REASON_UNSTAGED_TRACKED
        else:
            reason = REASON_NO_STAGED_CHANGES
        return replace(
            state,
            conflicted_paths=conflicted_paths,
            can_continue=can_continue,
            can_abort=True,
            can_skip=not (state.rebase and state.rebase.group_size > 1),
            reason=reason,
        )
