"""Сценарий создания коммита из индекса.

Сервис проверяет сообщение и наличие staged changes до запуска Git, а затем просит
Infrastructure выполнить ``git commit -F -``. Сообщение передаётся через stdin: оно
может содержать переводы строк, кавычки и Unicode и не должно попадать в командную
строку. Коммит включает только индекс: ``-a`` и пути не передаются, поэтому
незастейдженные изменения рабочей директории в него не попадают.

Проверка индекса выполняется по актуальному ``git status``, а не по снимку,
загруженному в интерфейс: между обновлением панели и нажатием кнопки файл могли
убрать из индекса снаружи. Ошибки Git (отказ хука, отсутствующий автор, unmerged
файлы) не скрываются: Presentation переводит их в понятный текст и показывает
технические подробности.
"""
from git_visualizer.localization import tr

from collections.abc import Sequence
from dataclasses import dataclass

from git_visualizer.application.errors import (
    AmendUnavailableError,
    CherryPickUnavailableError,
    OperationIncompleteError,
    RevertUnavailableError,
)
from git_visualizer.application.ports import GitRepositoryFactory, GitRepositoryPort
from git_visualizer.application.services.operation_service import (
    DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS,
    GitOperationService,
    GitOperationSnapshot,
)
from git_visualizer.domain.models import ChangedFile, Commit, GitOperationKind, Repository
from git_visualizer.domain.models.reset import ResetMode, ResetPreview, validate_reset
from git_visualizer.domain.models.commit import is_full_commit_hash
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitError


@dataclass(frozen=True, kw_only=True)
class AmendPreview:
    head_hash: str
    message: str
    staged_count: int


class CommitService:
    def __init__(self, git_repository_factory: GitRepositoryFactory) -> None:
        self._git_repository_factory = git_repository_factory

        self._operation_service = GitOperationService(git_repository_factory)

    @staticmethod
    def validate_message(message: str) -> str:
        """Проверяет сообщение коммита; возвращает его без изменений.

        Пустое сообщение и сообщение только из пробельных символов (пробелы,
        табуляции, переводы строк) недопустимы: Git отклонил бы такой коммит.
        Содержательный текст с ведущими или завершающими пробелами не обрезается —
        очистку выполняет Git при создании коммита.

        :raises ValueError: сообщение пустое или состоит только из пробелов.
        """
        if not message.strip():
            raise ValueError("Commit message must not be empty or whitespace-only")
        return message

    @staticmethod
    def has_staged_changes(changes: Sequence[ChangedFile]) -> bool:
        """Есть ли в индексе хотя бы одно изменение для коммита.

        Учитывается только ``staged_change``: незастейдженные и неотслеживаемые
        файлы, а также конфликты не дают права на коммит — Git взял бы в него
        содержимое индекса, а не рабочей директории.
        """
        return any(change.is_staged for change in changes)

    def prepare_reset(self, repository: Repository, oid: str, mode: ResetMode) -> ResetPreview:
        validate_reset(oid, mode)
        git = self._git_repository_factory(repository.path)
        snapshot = self._operation_service.get_snapshot(repository)
        if snapshot.state is not None or any(c.is_conflicted for c in snapshot.changes):
            raise ValueError(tr('Сброс недоступен: завершите текущую Git-операцию или разрешите конфликты.'))
        branch, head = git.get_current_branch(), git.get_head_commit()
        if not branch or "\ufffd" in branch or not head or not is_full_commit_hash(head):
            raise ValueError(tr('Сброс возможен только на локальной ветке с коммитом.'))
        if any("\ufffd" in p for c in snapshot.changes for p in (c.path, c.old_path or "")):
            raise ValueError(tr('Невозможно безопасно прочитать пути изменений.'))
        evidence = git.get_reset_evidence(oid=oid, mode=mode, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS)
        return ResetPreview(branch=branch, head=head, oid=oid, mode=mode,
                            changes=snapshot.changes, evidence=evidence)

    def reset(self, repository: Repository, expected: ResetPreview, *, hard_word: str = "") -> None:
        validate_reset(expected.oid, expected.mode)
        if expected.mode is ResetMode.HARD and hard_word != "HARD":
            raise ValueError(tr('Для Hard введите HARD.'))
        if expected.mode is ResetMode.SOFT and expected.head == expected.oid:
            raise ValueError(tr('Soft не меняет ничего: цель совпадает с HEAD.'))
        if self.prepare_reset(repository, expected.oid, expected.mode) != expected:
            raise ValueError(tr('Состояние изменилось. Ничего не записано. Проверьте новый предпросмотр.'))
        git = self._git_repository_factory(repository.path)
        git.reset_to_commit(oid=expected.oid, mode=expected.mode, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS)

    def prepare_amend(self, repository: Repository, head_hash: str) -> AmendPreview:
        """Читает полный текст и индекс для подтверждения Amend."""
        git = self._git_repository_factory(repository.path)
        return self._get_amend_preview(repository, git, head_hash)

    def amend(self, repository: Repository, head_hash: str, message: str) -> None:
        """Повторно проверяет предусловия под общим lock перед записью."""
        message = self.validate_message(message)
        git = self._git_repository_factory(repository.path)
        preview = self._get_amend_preview(repository, git, head_hash)
        changed_message = message if message != preview.message else None
        if changed_message is None and not preview.staged_count:
            raise AmendUnavailableError("no_changes")
        self._require_amend_head(git, head_hash)
        git.amend_commit(
            message=changed_message, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS
        )

    def _get_amend_preview(
        self, repository: Repository, git: GitRepositoryPort, head_hash: str
    ) -> AmendPreview:
        self._require_amend_head(git, head_hash)
        self._operation_service.ensure_writes_allowed(repository)
        changes = git.get_status()
        if any(change.is_conflicted for change in changes):
            raise AmendUnavailableError("unmerged_files")
        if not git.is_commit_writable():
            raise AmendUnavailableError("not_writable")
        return AmendPreview(
            head_hash=head_hash,
            message=git.get_commit_message(head_hash),
            staged_count=sum(change.is_staged for change in changes),
        )

    @staticmethod
    def _require_amend_head(git: GitRepositoryPort, head_hash: str) -> None:
        head = git.get_head_commit()
        if head is None:
            raise AmendUnavailableError("no_head")
        if head != head_hash:
            raise AmendUnavailableError("head_changed")

    def check_revert_destination(self, repository: Repository) -> None:
        """Проверяет HEAD и право записи для доступности действия в графе."""
        git = self._git_repository_factory(repository.path)
        self._require_patch_destination(repository, git, RevertUnavailableError)

    def revert(self, repository: Repository, commit: Commit) -> GitOperationSnapshot:
        """Отменяет один коммит из графа после повторной проверки под общим lock."""
        git = self._get_patch_source(repository, commit, RevertUnavailableError)
        timeout = DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS
        self._operation_service.ensure_writes_allowed(repository)
        self._require_patch_destination(repository, git, RevertUnavailableError)
        if git.get_status():
            raise RevertUnavailableError("dirty_worktree")

        try:
            git.revert_commit(commit_hash=commit.hash, timeout=timeout)
        except GitCommandError:
            snapshot = self._operation_service.get_snapshot(repository)
            if snapshot.state is None or snapshot.state.kind is not GitOperationKind.REVERT:
                raise
            return snapshot
        return self._operation_service.get_snapshot(repository)

    def check_cherry_pick(self, repository: Repository, commit: Commit) -> None:
        """Проверяет доступность Cherry-pick до подтверждения."""
        self._require_cherry_pick(repository, commit)

    def cherry_pick(
        self, repository: Repository, commit: Commit
    ) -> GitOperationSnapshot:
        """Переносит один коммит после повторной проверки под общим lock."""
        git = self._require_cherry_pick(repository, commit)
        try:
            git.cherry_pick_commit(
                commit_hash=commit.hash, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS
            )
        except GitError as command_error:
            try:
                snapshot = self._operation_service.get_snapshot(repository)
            except GitError as read_error:
                raise command_error from read_error
            if (
                isinstance(command_error, GitCommandError)
                and snapshot.state is not None
                and snapshot.state.kind is GitOperationKind.CHERRY_PICK
                and not snapshot.state.can_continue
            ):
                # Конфликт или пустой шаг. Остальные отказы Git показываем как ошибки.
                return snapshot
            raise

        snapshot = self._operation_service.get_snapshot(repository)
        if (
            snapshot.state is not None
            and snapshot.state.kind is not GitOperationKind.CHERRY_PICK
        ):
            raise OperationIncompleteError(snapshot.state)
        return snapshot

    def _require_cherry_pick(
        self, repository: Repository, commit: Commit
    ) -> GitRepositoryPort:
        git = self._get_patch_source(repository, commit, CherryPickUnavailableError)
        self._operation_service.ensure_writes_allowed(repository)
        head = self._require_patch_destination(
            repository, git, CherryPickUnavailableError
        )
        if git.get_status():
            raise CherryPickUnavailableError("dirty_worktree")
        if git.is_ancestor(
            ancestor_hash=commit.hash,
            descendant_hash=head,
            timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS,
        ):
            raise CherryPickUnavailableError("already_ancestor")
        return git

    def _get_patch_source(
        self,
        repository: Repository,
        commit: Commit,
        error_type: type[RevertUnavailableError] | type[CherryPickUnavailableError],
    ) -> GitRepositoryPort:
        if not is_full_commit_hash(commit.hash):
            raise error_type("invalid_hash")
        if commit.is_root:
            raise error_type("root_commit")
        if commit.is_merge:
            raise error_type("merge_commit")
        git = self._git_repository_factory(repository.path)
        parents = git.get_commit_parents(
            commit_hash=commit.hash, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS
        )
        if not parents:
            raise error_type("root_commit")
        if len(parents) != 1:
            raise error_type("merge_commit")
        if parents != commit.parent_hashes:
            raise error_type("target_changed")
        return git

    @staticmethod
    def _require_patch_destination(
        repository: Repository,
        git: GitRepositoryPort,
        error_type: type[RevertUnavailableError] | type[CherryPickUnavailableError],
    ) -> str:
        head = git.get_head_commit()
        if head is None:
            raise error_type("no_head")
        branch = git.get_current_branch()
        if branch is None:
            raise error_type("detached_head")
        if head != repository.head_commit or branch != repository.current_branch:
            raise error_type("head_changed")
        if not git.is_patch_operation_writable():
            raise error_type("not_writable")
        return head

    def commit(self, repository: Repository, message: str) -> None:
        """Создаёт коммит из staged changes с сообщением ``message``.

        Порядок проверок: сначала сообщение (дешёвая проверка без Git), затем
        фактическое состояние индекса. Только после этого запускается Git.

        :raises ValueError: сообщение пустое/из пробелов или в индексе нет изменений.
        :raises GitError: команда Git завершилась с ошибкой (пробрасывается без
            изменений; например, отказ Git-хука или отсутствие ``user.name`` /
            ``user.email``).
        """
        message = self.validate_message(message)
        git = self._git_repository_factory(repository.path)
        if not self.has_staged_changes(git.get_status()):
            raise ValueError("There are no staged changes to commit")
        git.commit(message)
