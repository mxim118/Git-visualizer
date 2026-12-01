"""Сценарии локальных тегов: список, создание и удаление (FR-TAG-01–04).

Теги — отдельный домен, но инфраструктура у них общая с ветками: список берётся
одним ``git for-each-ref refs/tags``, создание и удаление выполняются штатными
командами Git через ``GitRepositoryPort``. Сетевые операции (Push выбранного
тега, удаление тега на remote, Fetch с тегами) остаются в ``RemoteService``
(ТЗ 27.3): отдельного сетевого клиента и второго Fetch нет.

Имя тега проверяется по правилам Git (``check-ref-format refs/tags/<name>``);
недопустимое имя Git сообщает кодом 1 с пустым stderr, поэтому этот отказ
переводится в типизированную ошибку Application (решение 59), а не в
``GitErrorKind``. Существующие теги не перезаписываются. Annotated-тег требует
непустого сообщения; сообщение передаётся в Git через stdin и сохраняется
дословно.
"""

import re

from git_visualizer.application.errors import (
    InvalidTagMessageError,
    InvalidTagNameError,
    TagAlreadyExistsError,
    TagNotFoundError,
)
from git_visualizer.application.ports import (
    GitRepositoryFactory,
    GitRepositoryPort,
)
from git_visualizer.domain.models import Repository, Tag
from git_visualizer.infrastructure.git.git_errors import GitCommandError

_ASCII_WHITESPACE = " \t\r\n"
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def normalize_tag_name(name: str) -> str:
    """Проверяет заведомо недопустимое имя тега до запуска Git.

    Обрезает окружающие ASCII-пробелы. Пустое имя, имя из пробелов, ведущий
    дефис (его легко спутать с опцией команды) и управляющие символы (их нельзя
    безопасно передать процессу) отклоняются ``InvalidTagNameError``. Полный
    синтаксис проверяет Git в ``check-ref-format``.

    :return: имя без окружающих ASCII-пробелов.
    :raises InvalidTagNameError: имя заведомо недопустимо.
    """
    tag_name = name.strip(_ASCII_WHITESPACE)
    if not tag_name:
        raise InvalidTagNameError(tag_name)
    if tag_name.startswith("-"):
        raise InvalidTagNameError(tag_name)
    if _CONTROL_CHARS.search(tag_name):
        raise InvalidTagNameError(tag_name)
    return tag_name


def validate_tag_name(git: GitRepositoryPort, name: str) -> str:
    """Проверяет имя тега локально и через Git, не создавая ref.

    ``git check-ref-format refs/tags/<name>`` — авторитетная проверка синтаксиса.
    Недопустимое имя завершается кодом 1 с пустым stdout/stderr (решение 59):
    именно этот отказ переводится в ``InvalidTagNameError``. Прочие ошибки Git
    (нет репозитория, Git недоступен) пробрасываются без изменений, чтобы не
    выдавать их за недопустимое имя.

    :return: нормализованное имя тега.
    :raises InvalidTagNameError: имя недопустимо по правилам Git.
    :raises GitError: Git завершился с другой ошибкой.
    """
    tag_name = normalize_tag_name(name)
    try:
        git.validate_tag_name(tag_name)
    except GitCommandError as error:
        if error.returncode == 1 and not error.stderr.strip():
            raise InvalidTagNameError(tag_name) from None
        raise
    return tag_name


class TagService:
    """Список локальных тегов, создание lightweight/annotated и удаление."""

    def __init__(self, git_repository_factory: GitRepositoryFactory) -> None:
        self._git_repository_factory = git_repository_factory

    def get_tags(self, repository: Repository) -> tuple[Tag, ...]:
        """Локальные теги репозитория в порядке Git (по полному имени).

        :raises GitError: ошибка запуска или выполнения Git (пробрасывается).
        :raises GitOutputParseError: вывод Git не соответствует формату.
        """
        return self._git_repository_factory(repository.path).get_tags()

    def create_lightweight_tag(
        self, repository: Repository, name: str, commit_hash: str
    ) -> None:
        """Создаёт lightweight-тег на существующем коммите (FR-TAG-02).

        Имя проверяется по правилам Git, существующий тег с тем же именем не
        перезаписывается (``TagAlreadyExistsError``). Команда не меняет HEAD,
        рабочую директорию и индекс; подпись не выполняется.

        :raises InvalidTagNameError: имя заведомо или синтаксически недопустимо.
        :raises TagAlreadyExistsError: тег с таким именем уже существует.
        :raises ValueError: пустой hash коммита.
        :raises GitError: Git отказал (коммит не найден и т. п.).
        """
        git = self._git_repository_factory(repository.path)
        tag_name = validate_tag_name(git, name)
        commit = commit_hash.strip(_ASCII_WHITESPACE)
        if not commit:
            raise ValueError("Tag target commit must not be empty")
        self._ensure_tag_absent(git, tag_name)
        git.create_lightweight_tag(tag_name, commit)

    def create_annotated_tag(
        self,
        repository: Repository,
        name: str,
        commit_hash: str,
        message: str,
    ) -> None:
        """Создаёт annotated-тег с непустым сообщением (FR-TAG-03).

        Сообщение передаётся в Git через stdin (``-F -``) и сохраняется дословно:
        многострочный текст, пустые строки и отступы не обрезаются и не
        перекодируются. Пустое или состоящее из пробелов сообщение отклоняется до
        запуска Git: ``--cleanup=verbatim`` иначе создал бы тег с пустой
        аннотацией.

        :raises InvalidTagNameError: имя недопустимо.
        :raises TagAlreadyExistsError: тег с таким именем уже существует.
        :raises InvalidTagMessageError: сообщение пустое или только из пробелов.
        :raises ValueError: пустой hash коммита.
        :raises GitError: Git отказал (коммит не найден, нет identity теггера).
        """
        git = self._git_repository_factory(repository.path)
        tag_name = validate_tag_name(git, name)
        commit = commit_hash.strip(_ASCII_WHITESPACE)
        if not commit:
            raise ValueError("Tag target commit must not be empty")
        if not message.strip():
            raise InvalidTagMessageError(tag_name)
        self._ensure_tag_absent(git, tag_name)
        git.create_annotated_tag(tag_name, commit, message)

    def delete_tag(self, repository: Repository, name: str) -> None:
        """Удаляет выбранный локальный тег (FR-TAG-04).

        Удаляется только tag ref; целевой коммит и прочие refs не меняются.
        Отсутствующий тег отклоняется до запуска Git. При отказе Git локальный
        ref остаётся; повторная попытка автоматически не выполняется.

        :raises InvalidTagNameError: имя недопустимо.
        :raises TagNotFoundError: тег не найден.
        :raises GitError: Git отказал.
        """
        git = self._git_repository_factory(repository.path)
        tag_name = normalize_tag_name(name)
        if _find_tag(git.get_tags(), tag_name) is None:
            raise TagNotFoundError(tag_name)
        git.delete_tag(tag_name)

    @staticmethod
    def _ensure_tag_absent(git: GitRepositoryPort, tag_name: str) -> None:
        if _find_tag(git.get_tags(), tag_name) is not None:
            raise TagAlreadyExistsError(tag_name)


def _find_tag(tags: tuple[Tag, ...], name: str) -> Tag | None:
    return next((tag for tag in tags if tag.name == name), None)
