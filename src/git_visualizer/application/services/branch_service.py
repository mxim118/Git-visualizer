"""Сценарии получения, создания и переключения веток, настройки upstream.

Создание и переключение выполняются через ``git switch``. Перед созданием имя
проверяется по правилам Git (``check-ref-format --branch``); собственная проверка
Application отсекает только заведомо недопустимые значения (пустое имя, дефис в
начале, shorthand ``@{...}``). Tracking branch создаётся от уже известной
remote-tracking ветки одной командой ``git switch --track -c``: Fetch не
выполняется, remote не меняется, detached HEAD не мешает. Принудительных опций
нет: если незакоммиченные изменения конфликтуют с переключением, Git отказывает и
репозиторий остаётся неизменённым. После успешной операции снимок ``Repository``
устаревает (он описывает HEAD на момент открытия) — Presentation переоткрывает
репозиторий.

Назначение и снятие upstream работают с выбранной локальной веткой и не зависят
от HEAD: ветка может быть не текущей, а HEAD — detached. Upstream назначается
только из уже известных remote-tracking refs; сеть не используется. Ahead/Behind
считаются по локальным remote-tracking refs на момент последнего Fetch
(``git rev-list --left-right --count``). Отсутствие upstream, исчезнувшая
remote-tracking ветка и сбой подсчёта — разные состояния; нули вместо них не
подставляются.
"""
from git_visualizer.localization import tr

from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass

from git_visualizer.application.errors import (
    BranchAlreadyExistsError,
    BranchInUseError,
    BranchNotFoundError,
    MergeUnavailableError,
    OperationIncompleteError,
    OperationWriteBlockedError,
    RemoteTrackingBranchNotFoundError,
    UpstreamBranchNotFoundError,
    UpstreamNotConfiguredError,
)
from git_visualizer.application.ports import GitRepositoryFactory, GitRepositoryPort
from git_visualizer.application.services.operation_service import (
    DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS,
    GitOperationService,
    GitOperationSnapshot,
)
from git_visualizer.domain.enums import RefKind
from git_visualizer.domain.models import (
    Branch,
    BranchTrackingStatus,
    GitOperationKind,
    RefLabel,
    Repository,
    Tag,
)
from git_visualizer.domain.models.reflog import validate_recovery_target
from git_visualizer.domain.models.branch import validate_branch_pair
from git_visualizer.domain.models.snapshot import require_oid
from git_visualizer.domain.models.commit import is_full_commit_hash
from git_visualizer.infrastructure.git.git_errors import GitCommandError, GitError


@dataclass(frozen=True, kw_only=True)
class MergeResult:
    snapshot: GitOperationSnapshot
    already_up_to_date: bool = False


@dataclass(frozen=True, kw_only=True)
class RebasePreview:
    current: str
    current_oid: str
    onto: str
    onto_oid: str
    base_oid: str

    @property
    def unnecessary(self) -> bool:
        return self.onto_oid == self.base_oid


class BranchService:
    def __init__(self, git_repository_factory: GitRepositoryFactory) -> None:
        self._git_repository_factory = git_repository_factory
        self._operation_service = GitOperationService(git_repository_factory)

    def get_branches(self, repository: Repository) -> tuple[Branch, ...]:
        """Локальные и remote-tracking ветки репозитория.

        Порядок — как у Git (по полному имени, локальные раньше remote-tracking). Если у
        репозитория нет коммитов и текущая ветка ещё не создана (unborn), она добавляется
        первой с ``commit_hash=None`` и ``is_current=True``. При detached HEAD текущей ветки
        нет. Список настроенных remote — ``RepositoryService.get_remotes``, это другое.

        ``repository`` — снимок состояния HEAD: после операций, меняющих HEAD, репозиторий
        нужно открыть заново.

        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        git = self._git_repository_factory(repository.path)
        branches = git.get_branches()
        if repository.is_unborn and repository.current_branch is not None:
            unborn = Branch(
                name=repository.current_branch,
                is_remote=False,
                is_current=True,
                commit_hash=None,
            )
            branches = (unborn, *branches)
        return branches

    def resolve_branch_pair(
        self, repository: Repository, *, refs: tuple[str, str], timeout: float
    ) -> tuple[str, str]:
        validate_branch_pair(refs)
        git = self._git_repository_factory(repository.path)
        pair = git.resolve_branch_pair(refs=refs, timeout=timeout)
        if not isinstance(pair, tuple) or len(pair) != 2:
            raise ValueError("Invalid resolved branch pair")
        for oid in pair:
            require_oid(oid)
        return pair

    def preview_interactive_rebase(self, repository: Repository, base_oid: str):
        return self._git_repository_factory(repository.path).preview_interactive_rebase(base_oid, timeout=30.0)

    def start_interactive_rebase(self, repository: Repository, plan):
        plan.validate()
        self._git_repository_factory(repository.path).start_interactive_rebase(plan, timeout=120.0)

    def prepare_rebase(self, repository: Repository, onto_ref: str) -> RebasePreview:
        prefix = "refs/heads/"
        if not isinstance(onto_ref, str) or not onto_ref.startswith(prefix):
            raise ValueError(tr('Выберите локальную ветку.'))
        name = onto_ref[len(prefix):]
        if (not name or name.startswith("-") or name.endswith(".") or ".." in name or "@{" in name
                or "\ufffd" in name or any(ord(c)<33 or ord(c)==127 or c in "~^:?*[\\\\" for c in name)
                or any(not part or part.startswith(".") or part.endswith(".lock") for part in name.split("/"))):
            raise ValueError(tr('Недопустимое имя локальной ветки.'))
        git = self._git_repository_factory(repository.path)
        timeout = DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS
        status = self._operation_service.get_snapshot(repository)
        if status.state:
            raise OperationWriteBlockedError(status.state)
        if status.changes or not git.is_rebase_tree_clean(timeout=timeout):
            raise ValueError(tr('Для Rebase нужны чистые индекс и рабочее дерево, включая untracked.'))
        current, head = git.get_current_branch(), git.get_head_commit()
        if not current or "\ufffd" in current or not head or not is_full_commit_hash(head):
            raise ValueError(tr('Для Rebase нужна текущая локальная ветка с коммитом.'))
        if current == name:
            raise ValueError(tr('Нельзя перебазировать ветку на саму себя.'))
        current_oid = git.get_branch_tip(branch_name=current, timeout=timeout)
        onto_oid = git.get_branch_tip(branch_name=name, timeout=timeout)
        if head != current_oid:
            raise ValueError(tr('HEAD изменился. Обновите предпросмотр.'))
        base = git.rebase_merge_base(current_oid=current_oid, onto_oid=onto_oid, timeout=timeout)
        if base is None:
            raise ValueError(tr('Общий предок недоступен. Проверьте полноту истории.'))
        return RebasePreview(current=current, current_oid=head, onto=name, onto_oid=onto_oid, base_oid=base)

    def start_rebase(self, repository: Repository, expected: RebasePreview) -> None:
        if self.prepare_rebase(repository, "refs/heads/" + expected.onto) != expected:
            raise ValueError(tr('Вершины веток изменились. Нужно новое подтверждение.'))
        if expected.unnecessary:
            return
        git = self._git_repository_factory(repository.path)
        try:
            git.rebase_onto(onto_oid=expected.onto_oid, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS)
        except GitCommandError as err:
            if err.returncode != 1:
                raise
            snap = self._operation_service.get_snapshot(repository)
            step = snap.state.rebase if snap.state and snap.state.kind is GitOperationKind.REBASE else None
            if (not step or not snap.state.conflicted_paths or step.branch != expected.current or step.onto != expected.onto_oid
                    or step.original_head != expected.current_oid):
                raise
            # A stopped ordinary rebase is handled by the existing operation window.
            # Do not retry the original command, including after a timeout.

    def check_merge(self, repository: Repository, source_ref: str) -> None:
        """Проверяет Merge до подтверждения; tip для запуска не сохраняется."""
        git = self._git_repository_factory(repository.path)
        self._require_merge_source_tip(repository, git, source_ref)

    def merge(self, repository: Repository, source_ref: str) -> MergeResult:
        """Под общим lock перепроверяет условия и сливает актуальный tip."""
        git = self._git_repository_factory(repository.path)
        tip = self._require_merge_source_tip(repository, git, source_ref)
        try:
            git.merge_commit(
                source_commit_hash=tip, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS
            )
        except GitError as command_error:
            try:
                snapshot = self._operation_service.get_snapshot(repository)
            except GitError as read_error:
                raise command_error from read_error
            state = snapshot.state
            if (
                isinstance(command_error, GitCommandError)
                and state is not None
                and state.kind is GitOperationKind.MERGE
                and state.conflicted_paths
            ):
                return MergeResult(snapshot=snapshot)
            raise

        snapshot = self._operation_service.get_snapshot(repository)
        if snapshot.state is not None:
            raise OperationIncompleteError(snapshot.state)
        return MergeResult(
            snapshot=snapshot,
            already_up_to_date=(
                git.get_head_commit() == repository.head_commit and not snapshot.changes
            ),
        )

    def _require_merge_source_tip(
        self, repository: Repository, git: GitRepositoryPort, source_ref: str
    ) -> str:
        branch_name = source_ref.removeprefix("refs/heads/")
        if branch_name == source_ref or not branch_name or "\0" in branch_name:
            raise MergeUnavailableError("invalid_source")
        self._operation_service.ensure_writes_allowed(repository)
        head = git.get_head_commit()
        if head is None:
            raise MergeUnavailableError("no_head")
        branch = git.get_current_branch()
        if branch is None:
            raise MergeUnavailableError("detached_head")
        if branch == branch_name:
            raise MergeUnavailableError("self_merge")
        if head != repository.head_commit or branch != repository.current_branch:
            raise MergeUnavailableError("head_changed")
        if git.get_status():
            raise MergeUnavailableError("dirty_worktree")
        if not git.is_patch_operation_writable():
            raise MergeUnavailableError("not_writable")
        tip = git.get_branch_tip(
            branch_name=branch_name, timeout=DEFAULT_GIT_OPERATION_TIMEOUT_SECONDS
        )
        if not is_full_commit_hash(tip):
            raise MergeUnavailableError("invalid_source")
        return tip

    def get_ref_labels(
        self,
        repository: Repository,
        tags: Iterable[Tag] = (),
    ) -> Mapping[str, tuple[RefLabel, ...]]:
        """Метки для графа: hash коммита → все ссылки, указывающие на него."""
        return build_ref_labels(repository, self.get_branches(repository), tags)

    @staticmethod
    def validate_branch_name(name: str) -> str:
        """Проверяет заведомо недопустимое имя до запуска Git.

        Обрезает окружающие пробельные символы ASCII (пробел, табуляция, переводы
        строк): они не могут входить в имя ветки, а случайно введённые в начале или
        конце не должны мешать. Полная проверка синтаксиса refs остаётся за Git
        (``check-ref-format``); здесь отсекаются случаи, на которых Git отвечает
        ошибкой использования или разрешает неоднозначный shorthand:

        * пустое имя или имя только из пробельных символов;
        * имя, начинающееся с дефиса (его легко спутать с опцией команды);
        * ``@{...}`` — Git трактует это как ссылку на прошлое состояние HEAD, а не
          как имя новой ветки.

        :return: имя без окружающих ASCII-пробелов.
        :raises ValueError: имя пустое или заведомо недопустимо.
        """
        name = name.strip(" \t\r\n")
        if not name:
            raise ValueError("Branch name must not be empty or whitespace-only")
        if name.startswith("-"):
            raise ValueError("Branch name must not start with '-'")
        if "@{" in name:
            raise ValueError("Branch name must not contain '@{'")
        return name

    def create_recovery_branch(self, repository: Repository, *, name: str, oid: str) -> None:
        validate_recovery_target(name, oid)
        snapshot = self._operation_service.get_snapshot(repository)
        if snapshot.state is not None:
            raise OperationWriteBlockedError(snapshot.state)
        self._git_repository_factory(repository.path).create_recovery_branch(
            name=name, oid=oid, timeout=120)

    def create_branch(
        self,
        repository: Repository,
        name: str,
        *,
        start_point: str | None = None,
    ) -> None:
        """Создаёт локальную ветку и переключается на неё.

        ``start_point=None`` — от текущего ``HEAD``; иначе от выбранного коммита
        (передаётся hash). Существующая ветка не перезаписывается, а незакоммиченные
        изменения не удаляются: Git либо переносит их безопасно, либо отказывает,
        оставляя рабочую директорию и refs как были.

        :raises ValueError: пустое или заведомо недопустимое имя.
        :raises GitError: Git отклонил имя, ветка уже существует, коммит не найден
            или переключение небезопасно (пробрасывается без изменений).
        """
        name = self.validate_branch_name(name)
        if start_point is not None:
            start_point = start_point.strip()
            if not start_point:
                raise ValueError("Branch start point must not be empty")

        git = self._git_repository_factory(repository.path)
        git.validate_branch_name(name)
        git.create_branch(name, start_point=start_point)

    def switch_branch(self, repository: Repository, name: str) -> None:
        """Переключается на существующую локальную ветку через ``git switch``.

        Безопасность рабочей директории обеспечивает Git: приложение не передаёт
        опций принудительного переключения и не удаляет изменения. Если Git отказывает,
        причина приходит типизированной ошибкой, а репозиторий остаётся неизменным.

        :raises ValueError: пустое или заведомо недопустимое имя.
        :raises GitError: ветка не найдена, переключение перезаписало бы изменения
            или идёт незавершённая операция (пробрасывается без изменений).
        """
        name = self.validate_branch_name(name)
        git = self._git_repository_factory(repository.path)
        git.switch_branch(name)

    def rename_branch(
        self, repository: Repository, old_name: str, new_name: str
    ) -> None:
        """Переименовывает локальную ветку (FR-BRANCH-12).

        Работает и для текущей, и для не текущей ветки: HEAD остаётся на ней,
        upstream сохраняется по правилам ``git branch --move``. Новое имя
        проверяется через ``git check-ref-format --branch`` до изменения refs.
        Существующая ветка с новым именем не перезаписывается: Application
        сообщает об этом до запуска Git, а Git остаётся последней проверкой.

        :raises ValueError: пустое или заведомо недопустимое имя.
        :raises BranchNotFoundError: переименовываемой ветки нет.
        :raises BranchAlreadyExistsError: ветка с новым именем уже существует.
        :raises GitError: Git отказал (имя занято/недопустимо, ветка занята другим
            worktree) — пробрасывается без изменений.
        """
        old_name = self.validate_branch_name(old_name)
        new_name = self.validate_branch_name(new_name)
        if old_name == new_name:
            raise ValueError("New branch name must differ from the old one")

        git = self._git_repository_factory(repository.path)
        branches = git.get_branches()
        if _find_local_branch(branches, old_name) is None:
            raise BranchNotFoundError(old_name)
        if _find_local_branch(branches, new_name) is not None:
            raise BranchAlreadyExistsError(new_name)

        git.validate_branch_name(new_name)
        git.rename_branch(old_name, new_name)

    def delete_branch(self, repository: Repository, branch_name: str) -> None:
        """Безопасно удаляет локальную ветку (FR-BRANCH-13).

        Используется только ``git branch --delete``: неслитая или занятая ветка
        остаётся на месте, а Git сообщает причину. Принудительное удаление
        (``-D``) и любой fallback не выполняются. Текущую ветку приложение
        блокирует до запуска Git: её удаление из GUI невозможно.

        :raises ValueError: пустое или заведомо недопустимое имя.
        :raises BranchNotFoundError: ветки нет (её могли удалить снаружи).
        :raises BranchInUseError: ветка текущая.
        :raises GitError: Git отказал (ветка не слита, занята другим worktree,
            не найдена) — refs остаются без изменений.
        """
        branch_name = self.validate_branch_name(branch_name)
        git = self._git_repository_factory(repository.path)
        branch = _find_local_branch(git.get_branches(), branch_name)
        if branch is None:
            raise BranchNotFoundError(branch_name)
        if branch.is_current:
            raise BranchInUseError(branch_name, reason="current")

        git.delete_branch(branch_name)

    def create_tracking_branch(
        self, repository: Repository, remote_branch: str, local_name: str
    ) -> None:
        """Создаёт локальную tracking branch и переключается на неё (FR-BRANCH-08).

        ``remote_branch`` — короткое имя уже известной remote-tracking ветки
        (``origin/feature/x``); ``local_name`` — имя новой локальной ветки.
        Сеть не используется: Fetch не выполняется, настройки Remote не меняются.
        Ветка создаётся одной командой ``git switch --track -c``, поэтому HEAD,
        upstream и рабочая директория меняются только по правилам Git.

        Detached HEAD не является запретом: новая ветка создаётся от
        remote-tracking ref, а не от текущего HEAD. Dirty working tree также не
        блокируется приложением: если Git не может безопасно переключиться, он
        отказывает, а приложение не делает stash/reset/discard.

        До запуска Git проверяется, что remote-tracking ref существует, а
        локальная ветка с выбранным именем ещё не создана. Имя проверяется
        Application (заведомо недопустимые значения) и Git
        (``check-ref-format --branch``).

        :raises ValueError: пустое или заведомо недопустимое локальное имя.
        :raises RemoteTrackingBranchNotFoundError: remote-tracking ref не найден.
        :raises BranchAlreadyExistsError: локальная ветка уже существует.
        :raises GitError: Git отклонил имя, ref исчез или переключение небезопасно
            (пробрасывается без изменений).
        """
        local_name = self.validate_branch_name(local_name)
        remote_branch = remote_branch.strip()
        if not remote_branch:
            raise ValueError("Remote-tracking branch name must not be empty")

        git = self._git_repository_factory(repository.path)
        branches = git.get_branches()
        remote = _find_remote_branch(branches, remote_branch)
        if remote is None:
            raise RemoteTrackingBranchNotFoundError(remote_branch)
        if _find_local_branch(branches, local_name) is not None:
            raise BranchAlreadyExistsError(local_name)

        git.validate_branch_name(local_name)
        # Полное имя ref исключает неоднозначность короткого «origin/main».
        git.create_tracking_branch(local_name, remote.ref_name)

    def set_upstream(
        self, repository: Repository, branch_name: str, upstream: str
    ) -> None:
        """Назначает выбранной локальной ветке существующий upstream (FR-BRANCH-09).

        Операция не зависит от HEAD: ветка может быть не текущей, а HEAD —
        detached. Upstream выбирается только из уже известных remote-tracking
        refs; сеть не используется и автоматический Fetch не выполняется. До
        запуска Git проверяются локальная ветка и remote-tracking ref: при
        отсутствии любого из них команда не выполняется, а прежняя настройка
        upstream не очищается и не заменяется.

        :raises ValueError: пустое или недопустимое имя ветки/upstream.
        :raises BranchNotFoundError: локальная ветка не найдена.
        :raises UpstreamBranchNotFoundError: remote-tracking ветка не найдена.
        :raises GitError: Git отказал (пробрасывается без изменений).
        """
        branch_name = self.validate_branch_name(branch_name)
        upstream = upstream.strip()
        if not upstream:
            raise ValueError("Upstream branch name must not be empty")

        git = self._git_repository_factory(repository.path)
        branches = git.get_branches()
        if _find_local_branch(branches, branch_name) is None:
            raise BranchNotFoundError(branch_name)
        upstream_branch = _find_remote_branch(branches, upstream)
        if upstream_branch is None:
            raise UpstreamBranchNotFoundError(upstream)
        # Полное имя ref исключает неоднозначность короткого «origin/main».
        git.set_upstream(branch_name, upstream_branch.ref_name)

    def unset_upstream(self, repository: Repository, branch_name: str) -> None:
        """Снимает upstream с выбранной локальной ветки (FR-BRANCH-10).

        Удаляется только связь отслеживания: ветка, её коммит и remote-refs не
        меняются. HEAD не важен — ветка может быть не текущей, а HEAD может быть
        detached. Если upstream уже не настроен, Git не запускается.

        :raises ValueError: пустое или недопустимое имя.
        :raises BranchNotFoundError: локальная ветка не найдена.
        :raises UpstreamNotConfiguredError: у ветки нет настроенного upstream.
        :raises GitError: Git отказал (пробрасывается без изменений).
        """
        branch_name = self.validate_branch_name(branch_name)
        git = self._git_repository_factory(repository.path)
        branch = _find_local_branch(git.get_branches(), branch_name)
        if branch is None:
            raise BranchNotFoundError(branch_name)
        if branch.upstream is None:
            raise UpstreamNotConfiguredError(branch_name)
        git.unset_upstream(branch_name)

    def get_tracking_statuses(
        self, repository: Repository, branches: Iterable[Branch]
    ) -> Mapping[str, BranchTrackingStatus | None]:
        """Ahead/Behind локальных веток относительно их upstream (FR-BRANCH-11).

        Для каждой локальной ветки с настроенным upstream полный ref находится
        по уже загруженному списку ``branches``: сначала среди remote-tracking
        веток, затем среди локальных (upstream может быть локальной веткой при
        ``branch.<имя>.remote = .``). Полный ref обязателен: короткое имя вроде
        ``origin/main`` неоднозначно, если существует локальная ветка того же
        имени (решение 18). В том же worker native port считает проверяемый пакет, а
        недоказанные пары — отдельным ограниченным локальным чтением.

        Ключ результата — имя локальной ветки. Значение ``None`` означает, что
        upstream настроен и его ref существует, но посчитать расхождение не
        удалось. Ветки без upstream и ветки, у которых upstream «gone» (ref
        удалён), в результате отсутствуют: это отдельные состояния, которые
        Presentation различает по ``Branch.upstream``. Сеть не используется —
        значения относятся к remote-tracking refs последнего Fetch.

        :param repository: снимок репозитория (нужен только путь).
        :param branches: уже загруженный список веток.
        :raises GitError: ошибка создания доступа к репозиторию.
        """
        branches = tuple(branches)
        remote_refs = {
            branch.name: branch.ref_name
            for branch in branches
            if branch.is_remote
        }
        local_refs = {
            branch.name: branch.ref_name
            for branch in branches
            if not branch.is_remote
        }
        git = self._git_repository_factory(repository.path)
        eligible = {}
        pairs = {}
        for branch in branches:
            if branch.is_remote or branch.upstream is None or branch.commit_hash is None:
                continue
            upstream_ref = remote_refs.get(branch.upstream) or local_refs.get(branch.upstream)
            if upstream_ref is not None:
                eligible[branch.ref_name] = branch
                pairs[branch.ref_name] = upstream_ref
        if not pairs:
            return {}

        batch = getattr(git, "get_ahead_behind_batch", None)
        if batch is not None:
            try:
                counts = batch(branches=branches, pairs=pairs)
            except GitError:
                # The native port itself can use a guarded individual read.
                # An unsafe or failed batch is not permission to use an
                # unguarded operation as a retry.
                counts = {}
        else:
            # Backward-compatible injected ports with the previous contract.
            counts = {}
            for local_ref, upstream_ref in pairs.items():
                try:
                    counts[local_ref] = git.get_ahead_behind(
                        upstream_ref=upstream_ref, local_branch_ref=local_ref)
                except GitError:
                    counts[local_ref] = None

        statuses: dict[str, BranchTrackingStatus | None] = {}
        for local_ref, branch in eligible.items():
            value = counts.get(local_ref)
            if value is None:
                statuses[branch.name] = None
                continue
            behind, ahead = value
            statuses[branch.name] = BranchTrackingStatus(
                local_branch=branch.name, upstream=branch.upstream,
                ahead_count=ahead, behind_count=behind,
            )
        return statuses



def _find_local_branch(
    branches: Sequence[Branch], name: str
) -> Branch | None:
    return next(
        (
            branch
            for branch in branches
            if not branch.is_remote and branch.name == name
        ),
        None,
    )


def _find_remote_branch(
    branches: Sequence[Branch], name: str
) -> Branch | None:
    return next(
        (
            branch
            for branch in branches
            if branch.is_remote and branch.name == name
        ),
        None,
    )


def build_ref_labels(
    repository: Repository,
    branches: Iterable[Branch],
    tags: Iterable[Tag] = (),
) -> dict[str, tuple[RefLabel, ...]]:
    """Сопоставляет ссылки с коммитами для меток графа.

    Ключ — полный hash коммита; значение — метки всех ссылок на него, ни одна не теряется.
    Порядок меток детерминирован (решение 56): ``HEAD`` при detached HEAD, затем локальные
    ветки (текущая первой, остальные по имени), затем remote-tracking ветки по имени, затем
    теги по имени. У ветки без коммита (unborn) метки нет — ей некуда крепиться; тег без
    коммита (например, на tree/blob) метки не даёт. Ключи — только коммиты, на которые
    что-то указывает; коммитов без ссылок в словаре нет.

    При обычном (не detached) HEAD отдельной метки ``HEAD`` нет: текущая ветка помечена
    флагом ``is_current``.
    """
    grouped: dict[str, list[RefLabel]] = {}

    if repository.is_detached and repository.head_commit is not None:
        grouped.setdefault(repository.head_commit, []).append(
            RefLabel(name="HEAD", full_name="HEAD", kind=RefKind.DETACHED_HEAD, is_current=True)
        )

    ordered = sorted(branches, key=lambda b: (b.is_remote, not b.is_current, b.name))
    for branch in ordered:
        if branch.commit_hash is None:
            continue
        label = RefLabel(
            name=branch.name,
            full_name=branch.ref_name,
            kind=RefKind.REMOTE_BRANCH if branch.is_remote else RefKind.LOCAL_BRANCH,
            is_current=branch.is_current,
        )
        grouped.setdefault(branch.commit_hash, []).append(label)

    for tag in sorted(tags, key=lambda item: item.name):
        if tag.target_commit_hash is None:
            continue
        grouped.setdefault(tag.target_commit_hash, []).append(
            RefLabel(
                name=tag.name,
                full_name=tag.ref_name,
                kind=RefKind.TAG,
                is_current=False,
            )
        )

    return {commit_hash: tuple(labels) for commit_hash, labels in grouped.items()}
