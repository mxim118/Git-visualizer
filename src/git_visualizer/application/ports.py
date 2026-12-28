"""Абстракции доступа к Git, которые нужны сервисам Application.

Реализует их слой Infrastructure (``GitRepository``); сервисы зависят только от этого
описания, поэтому их можно тестировать с подменой, без запуска Git.
"""

from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Protocol

from git_visualizer.domain.enums import IdentityField, IdentityScope
from git_visualizer.domain.models.root_ignore import IgnoreMatch, IgnoreSnapshot
from git_visualizer.domain.models.clone import CloneOptions, CloneTarget, CloneCheckout
from git_visualizer.domain.models.git_config import ConfigApplyResult, ConfigPlan, ConfigSnapshot
from git_visualizer.domain.models.lfs import LFSDetail, LFSEntry, LFSOverview
from git_visualizer.domain.models.discard import DiscardState
from git_visualizer.domain.models.repository_location import RepositoryLocation
from git_visualizer.domain.models.worktree import WorktreeEntry, WorktreeSnapshot, WorktreeAddPlan, WorktreeRemovePlan
from git_visualizer.domain.models.submodule import GitlinkEntry, SubmoduleSnapshot, SubmoduleDetail, SubmoduleCheckoutPlan
from git_visualizer.domain.models.local_refresh import LocalRefs
from git_visualizer.domain.models.manual_write import ManualWriteEvidence
from git_visualizer.domain.models.auto_fetch import AutoFetchEvidence
from git_visualizer.domain.models.reflog import ReflogEntry
from git_visualizer.domain.models.snapshot import TreeEntry, BlameLine
from git_visualizer.domain.models.reset import ResetMode
from git_visualizer.domain.models.lease import LeasePreview, LeasePushOutcome
from git_visualizer.domain.models.interactive_rebase import RebasePreview as InteractivePreview, InteractiveRebasePlan
from git_visualizer.domain.models.bisect import BisectPreview, BisectState, BisectMark
from git_visualizer.domain.models import (
    Branch,
    ChangedFile,
    Commit,
    ComparedFile,
    Diff,
    FileChange,
    FileHistoryEntry,
    GitIdentity,
    GitOperationKind,
    GitOperationState,
    Remote,
    SearchQuery,
    StashEntry,
    Tag,
)


class LFSPort(Protocol):
    def overview(self, live: Callable[[], bool]) -> LFSOverview: ...
    def detail(self, entry: LFSEntry, live: Callable[[], bool]) -> LFSDetail: ...
    def restore(self, detail: LFSDetail, live: Callable[[], bool], claim: Callable[[], None]) -> LFSDetail: ...


class RootIgnorePort(Protocol):
    def snapshot(self) -> IgnoreSnapshot: ...
    def check(self, path: str) -> IgnoreMatch: ...
    def save(self, snapshot: IgnoreSnapshot, text: str, validate: Callable[[], None]) -> IgnoreSnapshot: ...


class GitRepositoryPort(Protocol):
    """Запросы к репозиторию в заданном каталоге."""

    def is_inside_work_tree(self) -> bool: ...

    def is_bare_repository(self) -> bool: ...

    def get_toplevel(self) -> Path: ...

    def root_ignore(self, location: RepositoryLocation) -> "RootIgnorePort": ...

    def lfs(self, location: RepositoryLocation) -> LFSPort: ...

    def get_repository_location(self) -> RepositoryLocation: ...

    def list_worktrees(self, *, timeout: float = 30) -> WorktreeSnapshot: ...

    def prepare_worktree_add(self, expected: WorktreeSnapshot, *, target: str,
                             branch: str | None, oid: str | None,
                             timeout: float = 30) -> WorktreeAddPlan: ...

    def prepare_worktree_remove(self, expected: WorktreeSnapshot, *, entry: WorktreeEntry,
                                timeout: float = 30) -> WorktreeRemovePlan: ...

    def apply_worktree(self, plan: WorktreeAddPlan | WorktreeRemovePlan, *,
                       timeout: float = 120, pre_write_check: Callable[[], object] | None = None
                       ) -> WorktreeSnapshot: ...

    def list_gitlinks(self, *, timeout: float = 30) -> SubmoduleSnapshot: ...

    def inspect_submodule(self, expected: SubmoduleSnapshot, *, entry: GitlinkEntry,
                          timeout: float = 30) -> SubmoduleDetail: ...

    def verify_submodule_open(self, expected: SubmoduleSnapshot, *, entry: GitlinkEntry,
                              timeout: float = 30) -> RepositoryLocation: ...

    def checkout_pinned_submodule(self, plan: SubmoduleCheckoutPlan, *, timeout: float = 120,
                                   pre_write_check: Callable[[], object] | None = None) -> SubmoduleSnapshot: ...

    def read_allowed_config(self, *, expected_location: RepositoryLocation,
                            timeout: float = 30) -> ConfigSnapshot: ...

    def apply_local_config(self, plan: ConfigPlan, *, timeout: float = 30,
                           pre_write_check: Callable[[], object] | None = None) -> ConfigApplyResult: ...

    def local_refresh_view(self, *, cancelled: Callable[[], bool] | None = None) -> 'GitRepositoryPort': ...

    def local_refresh_refs(self) -> LocalRefs: ...

    def remote_request_fingerprint(self) -> str: ...

    def manual_write_evidence(self, changes: Sequence[ChangedFile], *, active: bool) -> ManualWriteEvidence: ...

    def finish_local_refresh(self) -> None: ...

    def init_repository(self, target_path: Path) -> None: ...

    def clone_repository(
        self, *, source: str, destination: Path, timeout: float,
        options: CloneOptions | None = None, target_plan: CloneTarget | None = None,
        protocol: str | None = None,
    ) -> CloneCheckout | None: ...

    def get_current_branch(self) -> str | None: ...

    def get_head_commit(self) -> str | None: ...

    def get_reset_evidence(self, *, oid: str, mode: ResetMode, timeout: float) -> str: ...

    def reset_to_commit(self, *, oid: str, mode: ResetMode, timeout: float) -> None: ...

    def get_status(self) -> tuple[ChangedFile, ...]: ...

    def has_operation_markers(self) -> bool: ...

    def get_operation_state(
        self, *, timeout: float
    ) -> GitOperationState | None:
        """Обнаруживает незавершённую Merge/Revert/Cherry-pick/Rebase операцию.

        Маркеры читаются только через ``git rev-parse --git-path``;
        обычный Rebase и доказанные собственные Interactive Rebase/Bisect
        поддерживаются; внешний am, sequencer и недоказанная операция только
        читаются; противоречивые
        маркеры — ``UNKNOWN``. ``None`` — операции нет. ``conflicted_paths``
        заполняются текущими unmerged-записями; для rename/delete старый путь
        восстанавливается read-only запросом к Git. Возможности
        Continue/Skip/Abort рассчитывает Application по свежему status.
        """
        ...

    def get_operation_state_and_changes(
        self, *, timeout: float, known_changes: tuple[ChangedFile, ...] | None = None,
    ) -> tuple[GitOperationState | None, tuple[ChangedFile, ...]]:
        """Fresh state and the exact status used to derive its conflicts."""
        ...

    def preview_interactive_rebase(self, base_oid: str, *, timeout: float) -> InteractivePreview: ...

    def start_interactive_rebase(self, plan: InteractiveRebasePlan, *, timeout: float) -> None: ...

    def preview_bisect(self, good: str, bad: str, *, timeout: float) -> BisectPreview: ...

    def start_bisect(self, preview: BisectPreview, *, timeout: float) -> BisectState: ...

    def mark_bisect(self, mark: BisectMark, expected: BisectState, *, timeout: float) -> BisectState: ...

    def finish_bisect(self, expected: BisectState, *, timeout: float) -> BisectState: ...

    def read_conflict_stages(self, path: str, *, timeout: float): ...

    def save_resolution(self, document, text: str, *, timeout: float, is_current): ...

    def has_conflict_stages(self, path: str, *, timeout: float) -> bool: ...

    def stage_conflict_paths(
        self, *, paths: Sequence[str], timeout: float, pre_write_check: Callable[[], object] | None = None,
        editor_check: Callable[[], object] | None = None
    ) -> None:
        """Отмечает разрешёнными ровно переданные конфликтные пути.

        Команда не выполняет Stage All и не затрагивает посторонние изменения.
        Для rename/delete передаётся только unmerged-путь; для rename/rename каждый путь
        отмечается отдельно.
        """
        ...

    def continue_operation(
        self, *, kind: GitOperationKind, timeout: float, pre_write_check: Callable[[], object] | None = None
    ) -> None:
        """Продолжает операцию без интерактивного редактора."""
        ...

    def abort_operation(
        self, *, kind: GitOperationKind, timeout: float, pre_write_check: Callable[[], object] | None = None
    ) -> None:
        """Отменяет операцию соответствующей штатной командой Git."""
        ...

    def skip_operation(
        self, *, kind: GitOperationKind, timeout: float, pre_write_check: Callable[[], object] | None = None
    ) -> None:
        """Пропускает текущий шаг Cherry-pick/Revert/Rebase."""
        ...

    def stage_files(self, paths: Sequence[str]) -> None: ...

    def stage_all(self) -> None: ...

    def unstage_files(self, paths: Sequence[str]) -> None: ...

    def unstage_all(self) -> None: ...

    def apply_patch_to_index(
        self, patch: str, *, reverse: bool, check: bool
    ) -> None: ...

    def restore_files(self, paths: Sequence[str]) -> None: ...

    def get_discard_state(self, changes: Sequence[ChangedFile]) -> DiscardState: ...

    def delete_untracked_path(self, path: str, *, expected: tuple[int, ...]) -> None: ...

    def prune_discarded_dirs(self, roots: Sequence[str], leaves: Sequence[str]) -> None: ...

    def commit(self, message: str) -> None: ...

    def amend_commit(self, *, message: str | None, timeout: float) -> None: ...

    def revert_commit(self, *, commit_hash: str, timeout: float) -> None: ...

    def merge_commit(self, *, source_commit_hash: str, timeout: float) -> None: ...

    def get_commit_parents(self, *, commit_hash: str, timeout: float) -> tuple[str, ...]: ...

    def cherry_pick_commit(self, *, commit_hash: str, timeout: float) -> None: ...

    def is_ancestor(
        self, *, ancestor_hash: str, descendant_hash: str, timeout: float
    ) -> bool: ...

    def is_patch_operation_writable(self) -> bool: ...

    def get_commit_message(self, commit_hash: str) -> str: ...

    def is_commit_writable(self) -> bool: ...

    def get_worktree_diff(
        self,
        *,
        path: str,
        old_path: str | None,
        staged: bool,
        max_chars: int,
    ) -> Diff: ...

    def get_worktree_partial_diff(
        self, *, path: str, staged: bool, max_chars: int
    ) -> Diff: ...

    def get_branches(self) -> tuple[Branch, ...]: ...

    def resolve_branch_pair(self, *, refs: tuple[str, str], timeout: float) -> tuple[str, str]: ...

    def resolve_branch_ref(self, *, ref: str, timeout: float) -> str: ...

    def rebase_merge_base(self, *, current_oid: str, onto_oid: str, timeout: float) -> str | None: ...

    def is_rebase_tree_clean(self, *, timeout: float) -> bool: ...

    def rebase_onto(self, *, onto_oid: str, timeout: float) -> None: ...

    def get_branch_tip(self, *, branch_name: str, timeout: float) -> str: ...

    def get_tags(self) -> tuple[Tag, ...]: ...

    def validate_tag_name(self, name: str) -> None: ...

    def create_lightweight_tag(self, name: str, commit_hash: str) -> None: ...

    def create_annotated_tag(
        self, name: str, commit_hash: str, message: str
    ) -> None: ...

    def delete_tag(self, name: str) -> None: ...

    def get_stashes(self) -> tuple[StashEntry, ...]: ...

    def push_stash(self, message: str) -> None: ...

    def get_stash_show(self, selector: str, *, patch: bool) -> str: ...

    def get_stash_parents(self, commit_hash: str) -> tuple[str, ...]: ...

    def get_stash_untracked_show(
        self, commit_hash: str, *, patch: bool
    ) -> str: ...

    def apply_stash(self, selector: str) -> None: ...

    def pop_stash(self, selector: str) -> None: ...

    def drop_stash(self, selector: str) -> None: ...

    def validate_branch_name(self, name: str) -> None: ...

    def list_tree(self, *, oid: str, timeout: float) -> tuple[TreeEntry, ...]: ...

    def read_blob(self, *, oid: str, max_bytes: int, timeout: float) -> bytes: ...

    def blame_file(self, *, commit_hash: str, path: str, timeout: float) -> tuple[BlameLine, ...]: ...

    def read_reflog(self, *, skip: int, limit: int, timeout: float) -> tuple[ReflogEntry, ...]: ...

    def create_recovery_branch(self, *, name: str, oid: str, timeout: float) -> None: ...

    def create_branch(self, name: str, *, start_point: str | None = None) -> None: ...

    def switch_branch(self, name: str) -> None: ...

    def rename_branch(self, old_name: str, new_name: str) -> None: ...

    def delete_branch(self, branch_name: str) -> None: ...

    def create_tracking_branch(
        self, local_name: str, remote_branch_ref: str
    ) -> None: ...

    def set_upstream(self, branch_name: str, upstream_ref: str) -> None: ...

    def unset_upstream(self, branch_name: str) -> None: ...

    def get_ahead_behind(
        self, *, upstream_ref: str, local_branch_ref: str
    ) -> tuple[int, int]: ...

    def get_ahead_behind_batch(
        self, *, branches: Sequence[Branch], pairs: Mapping[str, str],
    ) -> Mapping[str, tuple[int, int] | None]: ...

    def get_remotes(self) -> tuple[Remote, ...]: ...

    def get_identity(self) -> GitIdentity: ...

    def set_identity_value(
        self, *, scope: IdentityScope, field: IdentityField, value: str
    ) -> None: ...

    def add_remote(self, name: str, url: str) -> None: ...

    def rename_remote(self, name: str, new_name: str) -> None: ...

    def set_remote_url(self, name: str, url: str) -> None: ...

    def remove_remote(self, name: str) -> None: ...

    def get_branch_upstream(self, branch_name: str) -> str | None: ...

    def fetch(self, remote_name: str, *, timeout: float, tags: bool = False) -> str: ...

    def inspect_auto_fetch(self, remote: str, *, allow_transport: Callable[[], bool] | None = None) -> AutoFetchEvidence: ...

    def fetch_tracking_only(self, remote: str, *, timeout: float) -> None: ...

    def auto_fetch_refs(self, remote: str) -> str: ...

    def pull_ff_only(self, *, timeout: float) -> str: ...

    def read_lease_preview(self, *, current: str, source_oid: str, timeout: float) -> LeasePreview: ...

    def push_with_lease(self, *, remote: str, branch: str, source_oid: str,
                        expected_oid: str, timeout: float) -> LeasePushOutcome: ...

    def push(self, *, timeout: float) -> str: ...

    def push_set_upstream(
        self, remote_name: str, branch_name: str, *, timeout: float
    ) -> str: ...

    def push_delete_branch(
        self, remote_name: str, branch_name: str, *, timeout: float
    ) -> str: ...

    def push_tag(
        self, remote_name: str, tag_name: str, *, timeout: float
    ) -> str: ...

    def delete_remote_tag(
        self, remote_name: str, tag_name: str, *, timeout: float
    ) -> str: ...

    def has_remote_tracking_ref(
        self, remote_name: str, branch_name: str
    ) -> bool: ...

    def delete_remote_tracking_ref(
        self, remote_name: str, branch_name: str
    ) -> None: ...

    def get_history(self, *, limit: int, skip: int = 0, local_only: bool = False) -> tuple[Commit, ...]: ...

    def search_commits(
        self, *, query: SearchQuery, limit: int, skip: int, timeout: float
    ) -> tuple[Commit, ...]:
        """Коммиты, сообщение которых содержит запрос (FR-HIST-09).

        Поиск идёт по всей доступной истории локальных веток, remote-tracking
        веток, тегов и ``HEAD``, не ограничиваясь загруженной страницей графа.
        ``query`` уже проверен и подготовлен Application: буквальный текст и
        готовый шаблон для ``--grep``; Infrastructure не толкует ввод как
        выражение. Возвращается не больше ``limit`` коммитов после ``skip`` в том
        же топологическом порядке, что и ``get_history``; чтение выполняется с
        таймаутом ``timeout``.
        """
        ...

    def get_commit_files(
        self, *, commit_hash: str, parent_hash: str | None, local_only: bool = False
    ) -> tuple[FileChange, ...]: ...

    def get_commit_file_diff(
        self,
        *,
        commit_hash: str,
        parent_hash: str | None,
        path: str,
        old_path: str | None,
        max_chars: int,
    ) -> Diff: ...

    def get_file_history(
        self,
        *,
        start_commit_hash: str,
        path: str,
        limit: int,
        skip: int,
        timeout: float,
    ) -> tuple[FileHistoryEntry, ...]:
        """История одного файла от стартового коммита вглубь его ancestry.

        Область ревизий — только ``start_commit_hash`` и его предки: ветки, теги
        и ``HEAD`` не добавляются (FR-HIST-10). ``--follow`` отслеживает цепочку
        переименований, ``-m`` даёт merge-коммит по разу на родителя;
        Infrastructure группирует подряд идущие записи с одинаковым hash и
        оставляет первую (изменение относительно первого родителя). ``--max-count``
        запрашивается кумулятивно (``skip + limit + 1``), ``--skip`` не
        используется: возвращаются записи с начала, поэтому Application
        отбрасывает первые ``skip`` после дедупликации. Если статус записи Git не
        сообщил и его не удалось определить fallback-вызовом, ``change_type``
        записи — ``None``. ``timeout`` передаётся в ``GitRunner`` явно.
        """
        ...

    def get_commit_comparison_files(
        self, *, base_hash: str, target_hash: str, timeout: float
    ) -> tuple[ComparedFile, ...]:
        """Файлы и статистика строк при переходе от дерева A к дереву B.

        Сравнение — ``git diff A B`` (не ``A...B`` и не merge-base). Порядок
        записей — как у Git; для rename/copy сохранены оба пути. Для бинарного
        файла ``additions`` и ``deletions`` — ``None``. ``timeout`` передаётся в
        ``GitRunner`` явно.
        """
        ...

    def get_commit_comparison_diff(
        self,
        *,
        base_hash: str,
        target_hash: str,
        path: str,
        old_path: str | None,
        max_chars: int,
        timeout: float,
    ) -> Diff:
        """Unified diff файла между деревьями A и B.

        ``Diff.base_commit_hash`` равен ``base_hash``. Для rename/copy
        передаются оба пути. Ограничение размера и признаки ``is_binary``/
        ``is_truncated`` — как у существующего diff коммита.
        """
        ...


# Создаёт доступ к репозиторию для каталога; связывается с реализацией при сборке приложения.
GitRepositoryFactory = Callable[[Path], GitRepositoryPort]


class GitVersionLike(Protocol):
    """Версия Git в том виде, в каком её возвращает низкоуровневый провайдер."""

    major: int
    minor: int
    patch: int
    raw: str


class GitVersionProvider(Protocol):
    """Определяет наличие Git и возвращает его версию (``git --version``)."""

    def get_version(self) -> GitVersionLike: ...
