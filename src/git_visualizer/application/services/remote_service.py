"""Сценарии remote: конфигурация, Fetch, безопасный Pull и Push текущей ветки.

Конфигурация (добавление, переименование, URL, удаление) выполняется штатными
командами Git и меняет только локальную конфигурацию репозитория: сервер и файлы
рабочей директории не затрагиваются. URL принимаются HTTPS, SSH и в виде
локального пути; сеть при изменении конфигурации не используется.

Сервис не хранит и не запрашивает пароли или токены: авторизацию выполняет Git
штатными механизмами (SSH, Git Credential Manager, credential helpers). ``Pull``
разрешён только как fast-forward (``--ff-only``): при расхождении веток ничего не
меняется, а ошибка Git пробрасывается без изменений. Force push, merge и rebase
не выполняются.

После успешной операции снимок ``Repository`` может устареть (сдвинулся HEAD,
обновились remote-tracking refs), поэтому Presentation переоткрывает репозиторий
и заново загружает историю/граф/ветки/Changes.
"""
from git_visualizer.localization import tr

import re
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from git_visualizer.application.errors import (
    InvalidRemoteNameError,
    InvalidRemoteUrlError,
    NoCurrentBranchError,
    RemoteBranchCleanupError,
    TagNotFoundError,
    UnknownRemoteError,
    UpstreamNotConfiguredError,
)
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.errors import OperationWriteBlockedError
from git_visualizer.domain.models.lease import LeasePreview, LeasePushOutcome, valid_ref_part
from git_visualizer.domain.models.auto_fetch import (
    AutoFetchConsent, AutoFetchOutcome, AutoFetchResult, valid_fetch_remote,
)
from git_visualizer.domain.models.repository_location import RepositoryLocation
from git_visualizer.application.ports import GitRepositoryFactory, GitRepositoryPort
from git_visualizer.application.services.tag_service import normalize_tag_name
from git_visualizer.domain.models import Remote, Repository
from git_visualizer.infrastructure.git.git_errors import (
    GitError, GitAutoFetchDeferred, GitAutoFetchUnavailable, GitCommandError, GitErrorKind, GitTimeoutError,
)

# Управляющие символы недопустимы в имени remote и в URL: Git либо отвергнет их,
# либо получит аргумент, который невозможно безопасно передать процессу.
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")
_URL_SCHEME = re.compile(r"^(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*)://")
_ASCII_WHITESPACE = " \t\r\n"

# Сетевые команды выполняются дольше локальных: 120 с — разумный предел для Fetch,
# Pull и Push среднего репозитория. Значение задаётся в Application и передаётся в
# Infrastructure, чтобы таймаут не был разбросан по командам.
DEFAULT_REMOTE_TIMEOUT_SECONDS = 120.0


@dataclass(frozen=True, kw_only=True)
class RemoteOperationContext:
    """Что за операция запущена — для индикации выполнения и текста ошибки.

    ``operation`` — ``"fetch"`` (обычный Fetch без тегов), ``"fetch-tags"``
    (явная опция ``--tags`` существующего Fetch), ``"pull"``, ``"push"``,
    ``"delete-branch"``, ``"push-tag"`` или ``"delete-tag"``.
    """

    operation: str  # "fetch" | "fetch-tags" | "pull" | "push" | "delete-branch" | ...
    remote: str | None = None
    branch: str | None = None
    tag: str | None = None


@dataclass(frozen=True, kw_only=True)
class RemoteOperationResult:
    """Результат успешной сетевой операции.

    ``operation`` — одна из операций ``RemoteOperationContext``; ``remote`` —
    выбранный remote (None, если операция шла по настроенному upstream);
    ``branch`` — текущая ветка или удалённая ветка для ``delete-branch``;
    ``tag`` — имя тега для ``push-tag``/``delete-tag``; ``upstream`` — upstream
    ветки после операции; ``output`` — вывод Git для показа.
    """

    operation: str
    remote: str | None = None
    branch: str | None = None
    tag: str | None = None
    upstream: str | None = None
    output: str = ""


@dataclass(frozen=True, kw_only=True)
class RemoteConfigurationContext:
    """Какая настройка remote выполняется — для индикации и текста ошибки.

    ``operation`` — ``"add"``, ``"edit"`` или ``"remove"``. ``remote_name`` —
    текущее имя remote (при добавлении — новое), ``new_name`` — новое имя при
    редактировании.
    """

    operation: str
    remote_name: str | None = None
    new_name: str | None = None


@dataclass(frozen=True, kw_only=True)
class RemoteConfigurationResult:
    """Результат успешной настройки remote и актуальный список remote."""

    operation: str
    remote_name: str | None = None
    new_name: str | None = None
    remotes: tuple[Remote, ...] = ()


class RemoteService:
    """Конфигурация remote, Fetch, Pull и Push текущей ветки через порт."""

    def __init__(
        self,
        git_repository_factory: GitRepositoryFactory,
        *,
        timeout: float = DEFAULT_REMOTE_TIMEOUT_SECONDS,
    ) -> None:
        if timeout <= 0:
            raise ValueError(f"Remote timeout must be positive, got {timeout}")
        self._git_repository_factory = git_repository_factory
        self._timeout = timeout

    @property
    def timeout(self) -> float:
        return self._timeout

    def request_fingerprint(self, repository: Repository) -> str | None:
        """A missing proof disables deferred requests, not ordinary remote commands."""
        try:
            return self._git_repository_factory(repository.path).remote_request_fingerprint()
        except (AttributeError, GitError, OSError, ValueError):
            return None

    def request_matches(self, repository: Repository, expected: str) -> bool:
        try:
            git = self._git_repository_factory(repository.path)
            return (git.get_head_commit() == repository.head_commit
                    and git.get_current_branch() == repository.current_branch
                    and git.remote_request_fingerprint() == expected)
        except (AttributeError, GitError, OSError, ValueError):
            return False

    # --- конфигурация remote ---

    def add_remote(
        self, repository: Repository, name: str, url: str
    ) -> RemoteConfigurationResult:
        """Добавляет remote в локальную конфигурацию.

        :raises InvalidRemoteNameError: имя пустое или содержит управляющие символы.
        :raises InvalidRemoteUrlError: URL пуст, содержит управляющие символы или
            имеет неполную схему (например, ``https://`` без хоста).
        :raises GitError: Git отказал (имя уже занято, недопустимое имя и т. п.).
        """
        remote_name = self.validate_remote_name(name)
        repository_url = self.validate_remote_url(url)
        git = self._git_repository_factory(repository.path)
        git.add_remote(remote_name, repository_url)
        return RemoteConfigurationResult(
            operation="add",
            remote_name=remote_name,
            remotes=git.get_remotes(),
        )

    def edit_remote(
        self,
        repository: Repository,
        name: str,
        *,
        new_name: str,
        url: str,
    ) -> RemoteConfigurationResult:
        """Меняет имя и/или URL существующего remote штатными командами Git.

        Сначала выполняется ``git remote rename`` (Git обновляет настройки
        отслеживающих веток и remote-tracking refs), затем ``git remote set-url``
        для нового имени. Если URL не изменился, ``set-url`` не вызывается.

        :raises InvalidRemoteNameError: текущее или новое имя недопустимо.
        :raises InvalidRemoteUrlError: URL недопустим.
        :raises UnknownRemoteError: remote с таким именем не настроен.
        :raises GitError: Git отказал (новое имя занято и т. п.).
        """
        remote_name = self.validate_remote_name(name)
        target_name = self.validate_remote_name(new_name)
        repository_url = self.validate_remote_url(url)

        git = self._git_repository_factory(repository.path)
        configured = {remote.name: remote for remote in git.get_remotes()}
        current = configured.get(remote_name)
        if current is None:
            raise UnknownRemoteError(remote_name)

        if target_name != remote_name:
            git.rename_remote(remote_name, target_name)
        current_url = current.fetch_url or current.push_url
        if repository_url != current_url:
            git.set_remote_url(target_name, repository_url)
        return RemoteConfigurationResult(
            operation="edit",
            remote_name=remote_name,
            new_name=target_name,
            remotes=git.get_remotes(),
        )

    def remove_remote(
        self, repository: Repository, name: str
    ) -> RemoteConfigurationResult:
        """Удаляет remote из локальной конфигурации.

        Удаляется только запись remote: рабочая директория и репозиторий на
        сервере не изменяются.

        :raises InvalidRemoteNameError: имя пустое или содержит управляющие символы.
        :raises UnknownRemoteError: remote с таким именем не настроен.
        :raises GitError: Git отказал.
        """
        remote_name = self.validate_remote_name(name)
        git = self._git_repository_factory(repository.path)
        configured = {remote.name for remote in git.get_remotes()}
        if remote_name not in configured:
            raise UnknownRemoteError(remote_name)
        git.remove_remote(remote_name)
        return RemoteConfigurationResult(
            operation="remove",
            remote_name=remote_name,
            remotes=git.get_remotes(),
        )

    @staticmethod
    def validate_remote_name(name: str) -> str:
        """Проверяет заведомо недопустимое имя remote до запуска Git.

        Полный синтаксис (пробелы, ``:``, ``?`` и т. п.) проверяет сам Git:
        ``git remote add`` откажет раньше, чем изменится конфигурация. Здесь
        отсекаются только значения, которые нельзя передать процессу.
        """
        remote_name = name.strip(_ASCII_WHITESPACE)
        if not remote_name:
            raise InvalidRemoteNameError("Remote name must not be empty")
        if _CONTROL_CHARS.search(remote_name):
            raise InvalidRemoteNameError(
                "Remote name must not contain control characters"
            )
        if remote_name.startswith("-"):
            # ``git remote rename``/``remove`` в Git 2.23 не принимают ``--``,
            # поэтому такое имя нельзя безопасно передать без риска, что Git
            # примет его за опцию.
            raise InvalidRemoteNameError("Remote name must not start with '-'")
        return remote_name

    @staticmethod
    def validate_remote_url(url: str) -> str:
        """Проверяет заведомо недопустимый URL remote до запуска Git.

        Поддерживаются HTTPS/SSH-ссылки и локальные пути. Git принимает почти
        любую строку как URL и сообщил бы об ошибке только при Fetch, поэтому
        пустой URL и неполная схема (``https://`` без хоста) отклоняются здесь.
        """
        repository_url = url.strip(_ASCII_WHITESPACE)
        if not repository_url:
            raise InvalidRemoteUrlError("Remote URL must not be empty")
        if _CONTROL_CHARS.search(repository_url):
            raise InvalidRemoteUrlError(
                "Remote URL must not contain control characters"
            )

        match = _URL_SCHEME.match(repository_url)
        if match is None:
            if "://" in repository_url:
                raise InvalidRemoteUrlError("Remote URL has an invalid scheme")
            # SCP-подобная ссылка (git@host:path) или локальный путь.
            return repository_url

        if any(character.isspace() for character in repository_url):
            raise InvalidRemoteUrlError("Remote URL must not contain whitespace")
        try:
            parts = urlsplit(repository_url)
        except ValueError as error:
            raise InvalidRemoteUrlError("Remote URL is malformed") from error
        if parts.scheme.lower() == "file":
            if not parts.path and not parts.netloc:
                raise InvalidRemoteUrlError("Remote URL has no path")
        elif parts.hostname is None:
            raise InvalidRemoteUrlError("Remote URL must contain a host")
        return repository_url

    # --- сетевые операции ---

    def inspect_auto_fetch(self, repository: Repository, location: RepositoryLocation, remote: str):
        """Read a safe destination fingerprint without invoking transport."""
        if not valid_fetch_remote(remote):
            raise GitAutoFetchUnavailable("Automatic Fetch destination is unavailable")
        git = self._git_repository_factory(repository.path)
        if git.get_repository_location() != location:
            raise GitAutoFetchUnavailable("Repository identity changed")
        return git.inspect_auto_fetch(remote)

    def auto_fetch(self, repository: Repository, consent: AutoFetchConsent, *, allow_transport=None) -> AutoFetchResult:
        """Only under the application's common-directory write reservation."""
        def result(outcome, *, attempted=False, refs_changed=None):
            return AutoFetchResult(outcome=outcome, attempted=attempted, refs_changed=refs_changed)
        if consent.paused is not None or not valid_fetch_remote(consent.remote):
            return result(AutoFetchOutcome.RECONFIRM)
        allowed = allow_transport if allow_transport is not None else lambda: True
        if not allowed():
            return result(AutoFetchOutcome.DEFERRED)
        git = self._git_repository_factory(repository.path)
        try:
            if git.get_repository_location() != consent.location:
                return result(AutoFetchOutcome.RECONFIRM)
            evidence = git.inspect_auto_fetch(consent.remote, allow_transport=allowed)
            if evidence.remote != consent.remote or evidence.fingerprint != consent.fingerprint:
                return result(AutoFetchOutcome.RECONFIRM)
            if git.has_operation_markers():
                return result(AutoFetchOutcome.DEFERRED)
            before = git.auto_fetch_refs(consent.remote)
        except GitTimeoutError:
            return result(AutoFetchOutcome.TIMEOUT)
        except (GitAutoFetchUnavailable, GitError, OSError, ValueError):
            return result(AutoFetchOutcome.RECONFIRM)

        if not allowed():
            return result(AutoFetchOutcome.DEFERRED)
        outcome = AutoFetchOutcome.SUCCESS
        try:
            git.fetch_tracking_only(consent.remote, timeout=min(self._timeout, 120.0))
        except GitAutoFetchDeferred:
            return result(AutoFetchOutcome.DEFERRED)
        except GitAutoFetchUnavailable:
            return result(AutoFetchOutcome.RECONFIRM)
        except GitTimeoutError:
            outcome = AutoFetchOutcome.TIMEOUT
        except GitCommandError as error:
            if error.kind in (GitErrorKind.AUTHENTICATION_FAILED, GitErrorKind.PERMISSION_DENIED):
                outcome = AutoFetchOutcome.AUTH
            elif error.kind in (GitErrorKind.NETWORK_ERROR, GitErrorKind.REMOTE_NOT_FOUND):
                outcome = AutoFetchOutcome.NETWORK
            else:
                outcome = AutoFetchOutcome.ERROR
        except (GitError, OSError, ValueError):
            outcome = AutoFetchOutcome.ERROR
        # A failed or killed Fetch may have updated refs; read them again,
        # with no second transport attempt and never claim an atomic rollback.
        try:
            changed = git.auto_fetch_refs(consent.remote) != before
        except (GitError, OSError, ValueError):
            changed = None
            if outcome is AutoFetchOutcome.SUCCESS:
                outcome = AutoFetchOutcome.ERROR
        return result(outcome, attempted=True, refs_changed=changed)

    def fetch(
        self, repository: Repository, remote_name: str, *, tags: bool = False,
        before_transport: Callable[[str | None], None] | None = None,
    ) -> RemoteOperationResult:
        """Получает изменения выбранного remote.

        ``tags=False`` — обычный Fetch без ``--tags``; поведение не менялось.
        ``tags=True`` — явная опция существующего Fetch (FR-TAG-06): к команде
        добавляется ``--tags``, и все теги remote появляются локально. Если
        локальный тег с тем же именем указывает на другой объект, Git
        отказывается перезаписывать его и завершается ошибкой
        (``GitErrorKind.TAG_FETCH_CONFLICT``); локальный тег сохраняется, а
        сетевой клиент не выполняет force-обновление.

        :raises UnknownRemoteError: remote с таким именем не настроен.
        :raises GitError: Git завершился с ошибкой (сеть, авторизация, права,
            конфликт тегов и т. п.).
        """
        name = remote_name.strip()
        if not name:
            raise ValueError("Remote name must not be empty")
        git = self._git_repository_factory(repository.path)
        self._ensure_configured(git, name)
        if before_transport is not None:
            before_transport(None)
        output = git.fetch(name, timeout=self._timeout, tags=tags)
        return RemoteOperationResult(
            operation="fetch-tags" if tags else "fetch",
            remote=name,
            output=output,
        )

    def pull(self, repository: Repository, *, before_transport: Callable[[str | None], None] | None = None) -> RemoteOperationResult:
        """Выполняет Pull текущей ветки только с ``--ff-only``.

        :raises NoCurrentBranchError: HEAD не указывает на локальную ветку.
        :raises UpstreamNotConfiguredError: у ветки нет настроенного upstream.
        :raises GitError: Git отказал (ветки разошлись, незакоммиченные изменения,
            сеть, авторизация и т. п.); состояние не «исправляется» приложением.
        """
        git = self._git_repository_factory(repository.path)
        branch = git.get_current_branch()
        if branch is None:
            raise NoCurrentBranchError()
        upstream = git.get_branch_upstream(branch)
        if upstream is None:
            raise UpstreamNotConfiguredError(branch)
        if before_transport is not None:
            before_transport(branch)
        output = git.pull_ff_only(timeout=self._timeout)
        return RemoteOperationResult(
            operation="pull",
            branch=branch,
            upstream=upstream,
            output=output,
        )

    def prepare_lease(self, repository: Repository, current_ref: str) -> LeasePreview:
        if (not isinstance(current_ref, str) or not current_ref.startswith("refs/heads/")
                or not valid_ref_part(current_ref[len("refs/heads/"):])):
            raise ValueError(tr('Выберите текущую локальную ветку.'))
        snap = GitOperationService(self._git_repository_factory).get_snapshot(repository)
        if snap.state:
            raise OperationWriteBlockedError(snap.state)
        if any(c.is_conflicted for c in snap.changes):
            raise ValueError(tr('Сначала разрешите конфликты.'))
        git = self._git_repository_factory(repository.path)
        branch, head = git.get_current_branch(), git.get_head_commit()
        if not branch or current_ref != "refs/heads/" + branch or not head:
            raise ValueError(tr('Текущая ветка или HEAD изменились. Обновите состояние.'))
        preview = git.read_lease_preview(current=branch,source_oid=head,timeout=self._timeout)
        if git.get_current_branch() != branch or git.get_head_commit() != head:
            raise ValueError(tr('HEAD изменился во время чтения. Отправка не начата.'))
        return preview

    def send_lease(self, repository: Repository, expected: LeasePreview, *, typed_branch: str) -> LeasePushOutcome:
        if typed_branch != expected.branch:
            raise ValueError(tr('Введите точное имя целевой ветки.'))
        live = self.prepare_lease(repository, "refs/heads/" + expected.current)
        if live != expected:
            raise ValueError(tr('HEAD, tracking ref или конфигурация изменились. Отправка не начата. Заново откройте предпросмотр после проверки истории.'))
        # Pass only the originally confirmed values, never a refreshed expectation.
        git = self._git_repository_factory(repository.path)
        return git.push_with_lease(remote=expected.remote,branch=expected.branch,
            source_oid=expected.source_oid,expected_oid=expected.expected_oid,timeout=self._timeout)

    def push(self, repository: Repository, *, before_transport: Callable[[str | None], None] | None = None) -> RemoteOperationResult:
        """Отправляет текущую ветку в настроенный upstream (``git push``).

        :raises NoCurrentBranchError: HEAD не указывает на локальную ветку.
        :raises UpstreamNotConfiguredError: upstream отсутствует; для первого Push
            нужен явный выбор remote (``push_initial``).
        :raises GitError: Git отказал (non-fast-forward, права, авторизация, сеть).
        """
        git = self._git_repository_factory(repository.path)
        branch = git.get_current_branch()
        if branch is None:
            raise NoCurrentBranchError()
        upstream = git.get_branch_upstream(branch)
        if upstream is None:
            raise UpstreamNotConfiguredError(branch)
        if before_transport is not None:
            before_transport(branch)
        output = git.push(timeout=self._timeout)
        return RemoteOperationResult(
            operation="push",
            branch=branch,
            upstream=upstream,
            output=output,
        )

    def push_initial(
        self, repository: Repository, remote_name: str, *, before_transport: Callable[[str | None], None] | None = None,
    ) -> RemoteOperationResult:
        """Первый Push текущей ветки с явным remote и настройкой upstream (``-u``).

        :raises UnknownRemoteError: remote с таким именем не настроен.
        :raises NoCurrentBranchError: HEAD не указывает на локальную ветку.
        :raises GitError: Git отказал (права, авторизация, сеть, non-fast-forward).
        """
        name = remote_name.strip()
        if not name:
            raise ValueError("Remote name must not be empty")
        git = self._git_repository_factory(repository.path)
        branch = git.get_current_branch()
        if branch is None:
            raise NoCurrentBranchError()
        self._ensure_configured(git, name)
        if before_transport is not None:
            before_transport(branch)
        output = git.push_set_upstream(name, branch, timeout=self._timeout)
        # Первый push настраивает branch.<имя>.remote/merge. Читаем фактическое
        # значение: у remote может быть нестандартный fetch refspec.
        upstream = git.get_branch_upstream(branch) or f"{name}/{branch}"
        return RemoteOperationResult(
            operation="push",
            remote=name,
            branch=branch,
            upstream=upstream,
            output=output,
        )

    def delete_remote_branch(
        self, repository: Repository, remote_name: str, branch_name: str
    ) -> RemoteOperationResult:
        """Удаляет ветку на выбранном remote (FR-BRANCH-14).

        Сетевая операция выполняется единственной командой
        ``git push --delete <remote> <branch>`` с сетевым timeout (120 с). После
        успешного ответа сервера Git обычно уже удалил локальный remote-tracking
        ref; если он всё же остался, удаляется только он
        (``git update-ref -d refs/remotes/<remote>/<branch>``). ``git branch
        --delete --remotes`` не используется, одноимённая локальная ветка и
        upstream других веток не затрагиваются.

        При отказе сервера или сети исключение пробрасывается без изменений:
        локальные refs и upstream не очищаются, повторная команда не выполняется.

        :raises InvalidRemoteNameError: имя remote пустое или недопустимо.
        :raises UnknownRemoteError: remote не настроен в репозитории.
        :raises ValueError: пустое имя ветки.
        :raises GitError: Git отказал (ветка не найдена, нет прав, сеть,
            авторизация, отказ сервера).
        :raises RemoteBranchCleanupError: серверная ветка удалена, но локальный
            tracking ref удалить не удалось (частичный успех).
        """
        name = self.validate_remote_name(remote_name)
        branch = branch_name.strip()
        if not branch:
            raise ValueError("Branch name must not be empty")

        git = self._git_repository_factory(repository.path)
        self._ensure_configured(git, name)
        output = git.push_delete_branch(name, branch, timeout=self._timeout)

        try:
            if git.has_remote_tracking_ref(name, branch):
                git.delete_remote_tracking_ref(name, branch)
        except GitError as error:
            # Серверная ветка уже удалена: повторная сетевая операция запрещена,
            # Presentation покажет частичный успех и перечитает refs.
            raise RemoteBranchCleanupError(
                remote_name=name, branch_name=branch
            ) from error

        return RemoteOperationResult(
            operation="delete-branch",
            remote=name,
            branch=branch,
            output=output,
        )

    def push_tag(
        self, repository: Repository, remote_name: str, tag_name: str, *,
        before_transport: Callable[[str | None], None] | None = None,
    ) -> RemoteOperationResult:
        """Отправляет один выбранный локальный тег на remote (FR-TAG-05).

        Сетевая операция идёт через существующий ``RemoteService`` с timeout
        120 с и общим ключом Remote-операций в ``TaskRunner``. Команда —
        ``git push <remote> refs/tags/<name>``: отправляется только этот тег,
        ``--tags`` и ``--force`` не используются. Локальный тег не меняется;
        при отказе сервера/сети force-обновление не выполняется.

        :raises InvalidRemoteNameError: имя remote пустое или недопустимо.
        :raises UnknownRemoteError: remote не настроен.
        :raises TagNotFoundError: локального тега с таким именем нет.
        :raises InvalidTagNameError: имя тега заведомо недопустимо.
        :raises GitError: Git отказал (конфликт тега на сервере, права,
            авторизация, сеть).
        """
        name = self.validate_remote_name(remote_name)
        tag = normalize_tag_name(tag_name)
        git = self._git_repository_factory(repository.path)
        self._ensure_configured(git, name)
        if not any(tag_item.name == tag for tag_item in git.get_tags()):
            raise TagNotFoundError(tag)
        if before_transport is not None:
            before_transport(None)
        output = git.push_tag(name, tag, timeout=self._timeout)
        return RemoteOperationResult(
            operation="push-tag", remote=name, tag=tag, output=output
        )

    def delete_remote_tag(
        self, repository: Repository, remote_name: str, tag_name: str
    ) -> RemoteOperationResult:
        """Удаляет один выбранный тег на remote (FR-TAG-07).

        Команда — ``git push <remote> :refs/tags/<name>``: удаляется только
        указанный tag ref на сервере. Локальный тег **не** удаляется и не
        меняется, как и остальные теги и ветки. ``--force`` не используется,
        повторная попытка автоматически не выполняется. Подтверждение с именем
        remote и тега запрашивает Presentation до вызова метода.

        :raises InvalidRemoteNameError: имя remote пустое или недопустимо.
        :raises UnknownRemoteError: remote не настроен.
        :raises InvalidTagNameError: имя тега заведомо недопустимо.
        :raises GitError: Git отказал (тег отсутствует на сервере, нет прав,
            сеть, авторизация).
        """
        name = self.validate_remote_name(remote_name)
        tag = normalize_tag_name(tag_name)
        git = self._git_repository_factory(repository.path)
        self._ensure_configured(git, name)
        output = git.delete_remote_tag(name, tag, timeout=self._timeout)
        return RemoteOperationResult(
            operation="delete-tag", remote=name, tag=tag, output=output
        )

    @staticmethod
    def _ensure_configured(git: GitRepositoryPort, remote_name: str) -> None:
        configured = {remote.name for remote in git.get_remotes()}
        if remote_name not in configured:
            raise UnknownRemoteError(remote_name)
