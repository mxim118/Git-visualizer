"""Сценарий получения истории коммитов.

История загружается страницами (ТЗ FR-HIST-07): при открытии репозитория и
обновлении запрашиваются последние ``limit`` коммитов, а более старые
догружаются повторным запросом с ``skip``. Признак «загружена не вся история»
считается здесь, без дополнительных команд Git: у Infrastructure запрашивается
на один коммит больше лимита, и лишний коммит означает, что страница не
последняя. ``len == limit`` такой однозначности не даёт.

Поиск коммитов по сообщениям (FR-HIST-09) использует тот же ``HistoryPage`` и
тот же механизм страниц. Здесь же проверяется пользовательский запрос и
формируется безопасный шаблон для ``--grep``: пользовательский ввод никогда не
передаётся как произвольное регулярное выражение.
"""

from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, tzinfo

from git_visualizer.application.errors import (
    SEARCH_QUERY_EMPTY,
    SEARCH_QUERY_MULTILINE,
    SEARCH_QUERY_TOO_LONG,
    SEARCH_QUERY_NUL,
    SEARCH_QUERY_DATES,
    SEARCH_QUERY_BRANCH,
    SEARCH_QUERY_INVALID,
    InvalidSearchQueryError,
)
from git_visualizer.domain.models.reflog import ReflogEntry
from git_visualizer.domain.models.search import SearchFilters
from git_visualizer.domain.models.branch import is_comparable_branch_ref
from git_visualizer.domain.models.snapshot import require_oid
from git_visualizer.application.ports import GitRepositoryFactory
from git_visualizer.domain.models import Commit, FileHistoryEntry, Repository, SearchQuery

# Сколько коммитов загружается при первоначальном открытии и — такой же
# страницей — при каждом «Загрузить ещё» (ТЗ FR-HIST-07: 2 000–5 000).
# Единственное место, где задано это число: позже оно станет пользовательской
# настройкой (итерация 8), и менять придётся только здесь.
# Infrastructure значения по умолчанию не имеет.
DEFAULT_HISTORY_LIMIT = 3000

# Размер страницы результатов поиска (ТЗ 39.1 п. 9). Пользовательская настройка
# ``history/limit`` к поиску не применяется: поиск идёт по всей истории и не
# должен зависеть от того, сколько коммитов загружено в граф.
SEARCH_RESULT_LIMIT = 100

# Максимальная длина запроса поиска в символах (ТЗ 39.1 п. 6). Более длинный
# запрос отклоняется до запуска Git.
MAX_SEARCH_QUERY_LENGTH = 256

# Поиск проходит по всей доступной истории и может быть долгим; отдельный
# таймаут передаётся в порт явно (ТЗ 37.4).
DEFAULT_SEARCH_TIMEOUT_SECONDS = 120.0

# Размер страницы истории файла (ТЗ §39.5 п. 4, §44). Не зависит от
# пользовательской настройки ``history/limit``: история файла идёт по ancestry
# одного коммита и не должна зависеть от того, сколько коммитов загружено в граф.
DEFAULT_FILE_HISTORY_LIMIT = 100

# История файла проходит по истории одного пути и может быть долгой; таймаут
# передаётся в порт явно (ТЗ §37.4).
DEFAULT_FILE_HISTORY_TIMEOUT_SECONDS = 120.0

# PCRE-литерал открывается и закрывается этими последовательностями. Внутри
# \Q...\E PCRE не понимает \E как литерал, поэтому вхождение приходится
# закрывать и открывать литерал заново (см. ``_pcre_literal``).
_PCRE_QUOTE_START = "\\Q"
_PCRE_QUOTE_END = "\\E"


def _normalize_search_text(value: str) -> str:
    if not isinstance(value, str):
        raise InvalidSearchQueryError(SEARCH_QUERY_INVALID)
    if "\0" in value:
        raise InvalidSearchQueryError(SEARCH_QUERY_NUL)
    if "\r" in value or "\n" in value:
        raise InvalidSearchQueryError(SEARCH_QUERY_MULTILINE)
    text = value.strip()
    if len(text) > MAX_SEARCH_QUERY_LENGTH:
        raise InvalidSearchQueryError(SEARCH_QUERY_TOO_LONG, max_length=MAX_SEARCH_QUERY_LENGTH)
    try:
        text.encode("utf-8")
    except UnicodeError:
        raise InvalidSearchQueryError(SEARCH_QUERY_INVALID) from None
    return text


def _search_literals(text: str, author: str) -> tuple[str, str, bool]:
    regexp = not text.isascii() or not author.isascii()
    # Git has one regexp mode for both filters: quote BOTH when either is Unicode.
    return (_pcre_literal(text) if regexp and text else text,
            _pcre_literal(author) if regexp and author else author, regexp)


def search_date_bounds(date_from: date | None, date_to: date | None,
                       *, zone: tzinfo | None = None) -> tuple[int | None, int | None]:
    """Inclusive local calendar bounds; compute each midnight separately.

    With no explicit zone, naive timestamp() uses the computer's local rules
    for that date, not the current fixed UTC offset. An injected zone is useful
    for deterministic DST tests; a day need not contain 24 hours.
    """
    if any(value is not None and type(value) is not date for value in (date_from, date_to)):
        raise InvalidSearchQueryError(SEARCH_QUERY_DATES)
    if date_from is not None and date_to is not None and date_from > date_to:
        raise InvalidSearchQueryError(SEARCH_QUERY_DATES)
    try:
        def midnight(day):
            return int(datetime.combine(day, time.min, tzinfo=zone).timestamp())
        since = midnight(date_from) if date_from is not None else None
        until = midnight(date_to + timedelta(days=1)) - 1 if date_to is not None else None
    except (ValueError, OSError, OverflowError):
        raise InvalidSearchQueryError(SEARCH_QUERY_DATES) from None
    if (since is not None and since < 0 or until is not None and until < 0
            or since is not None and until is not None and since > until):
        raise InvalidSearchQueryError(SEARCH_QUERY_DATES)
    return since, until


def prepare_search_query(query: str, *, author: str = "", date_from: date | None = None,
                         date_to: date | None = None, branch_oid: str | None = None,
                         branch_ref: str | None = None, zone: tzinfo | None = None,
                         _resolve_branch: bool = False) -> SearchQuery:
    """Prepare a literal message/author query or any other nonempty filter."""
    text, author = _normalize_search_text(query), _normalize_search_text(author)
    since, until = search_date_bounds(date_from, date_to, zone=zone)
    if branch_ref is not None and not is_comparable_branch_ref(branch_ref):
        raise InvalidSearchQueryError(SEARCH_QUERY_BRANCH)
    if branch_oid is not None:
        try:
            require_oid(branch_oid)
        except ValueError:
            raise InvalidSearchQueryError(SEARCH_QUERY_BRANCH) from None
    elif branch_ref is not None and not _resolve_branch:
        raise InvalidSearchQueryError(SEARCH_QUERY_BRANCH)
    if not (text or author or since is not None or until is not None or branch_oid or branch_ref):
        raise InvalidSearchQueryError(SEARCH_QUERY_EMPTY)
    pattern, author_pattern, regexp = _search_literals(text, author)
    return SearchQuery(text=text, pattern=pattern, is_regexp=regexp,
                       author=author, author_pattern=author_pattern, since=since, until=until,
                       branch_oid=branch_oid, branch_ref=branch_ref,
                       date_from=date_from, date_to=date_to)


def validate_prepared_search(query: SearchQuery) -> None:
    """Reject malformed or nonliteral prepared values at the Application boundary."""
    if not isinstance(query, SearchQuery):
        raise InvalidSearchQueryError(SEARCH_QUERY_INVALID)
    text, author = _normalize_search_text(query.text), _normalize_search_text(query.author)
    if (text != query.text or author != query.author
            or (query.pattern, query.author_pattern, query.is_regexp) != _search_literals(text, author)):
        raise InvalidSearchQueryError(SEARCH_QUERY_INVALID)
    if (any(value is not None and type(value) is not date for value in (query.date_from, query.date_to))
            or query.date_from is not None and query.since is None
            or query.date_to is not None and query.until is None
            or query.date_from is not None and query.date_to is not None and query.date_from > query.date_to):
        raise InvalidSearchQueryError(SEARCH_QUERY_DATES)
    if any(value is not None and (type(value) is not int or value < 0)
           for value in (query.since, query.until)):
        raise InvalidSearchQueryError(SEARCH_QUERY_DATES)
    if query.since is not None and query.until is not None and query.since > query.until:
        raise InvalidSearchQueryError(SEARCH_QUERY_DATES)
    if query.branch_ref is not None and (not is_comparable_branch_ref(query.branch_ref) or query.branch_oid is None):
        raise InvalidSearchQueryError(SEARCH_QUERY_BRANCH)
    if query.branch_oid is not None:
        try:
            require_oid(query.branch_oid)
        except ValueError:
            raise InvalidSearchQueryError(SEARCH_QUERY_BRANCH) from None
    if not (text or author or query.since is not None or query.until is not None or query.branch_oid):
        raise InvalidSearchQueryError(SEARCH_QUERY_EMPTY)


def _pcre_literal(text: str) -> str:
    """Возвращает ``\\Q<text>\\E``; вхождение ``\\E`` не завершает литерал раньше.

    PCRE не экранирует ``\\E`` внутри литерала, поэтому каждое вхождение
    закрывается (``\\E``), добавляется буквальная последовательность ``\\E``
    (``\\\\E``) и литерал открывается заново (``\\Q``).
    """
    escaped = text.replace(_PCRE_QUOTE_END, f"{_PCRE_QUOTE_END}\\\\E{_PCRE_QUOTE_START}")
    return f"{_PCRE_QUOTE_START}{escaped}{_PCRE_QUOTE_END}"


@dataclass(frozen=True, kw_only=True)
class HistoryPage:
    """Страница истории: коммиты страницы и признак, что есть более старые.

    ``commits`` — не больше запрошенного лимита, в топологическом порядке.
    ``has_more`` — среди refs репозитория есть коммиты старше последнего
    загруженного, то есть история обрезана лимитом и её можно догрузить.
    """

    commits: tuple[Commit, ...]
    has_more: bool


@dataclass(frozen=True, kw_only=True)
class FileHistoryPage:
    """Страница истории файла: записи страницы и признак более старых.

    ``entries`` — не больше запрошенного лимита, от нового коммита к старому.
    ``has_more`` — в истории файла есть записи старше последней показанной, то
    есть страница обрезана лимитом и её можно догрузить.
    """

    entries: tuple[FileHistoryEntry, ...]
    has_more: bool


@dataclass(frozen=True, kw_only=True)
class ReflogPage:
    entries: tuple[ReflogEntry, ...]
    has_more: bool
    offset: int


class HistoryService:
    def __init__(self, git_repository_factory: GitRepositoryFactory) -> None:
        self._git_repository_factory = git_repository_factory

    def get_reflog_page(self, repository: Repository, *, skip: int = 0,
                        first: ReflogEntry | None = None) -> ReflogPage:
        if type(skip) is not int or skip < 0 or (skip and first is None):
            raise ValueError("Invalid reflog cursor")
        git = self._git_repository_factory(repository.path)
        if skip and git.read_reflog(skip=0, limit=1, timeout=30) != (first,):
            skip = 0  # Best-effort drift detection; identity for recovery is the OID.
        rows = git.read_reflog(skip=skip, limit=101, timeout=30)
        return ReflogPage(entries=rows[:100], has_more=len(rows) > 100, offset=skip)

    def get_history(
        self,
        repository: Repository,
        *,
        limit: int = DEFAULT_HISTORY_LIMIT,
        skip: int = 0,
        local_only: bool = False,
    ) -> HistoryPage:
        """Страница истории открытого репозитория: все локальные и remote-tracking
        ветки, теги и ``HEAD`` (FR-HIST-01, FR-HIST-08).

        Порядок топологический (потомок раньше родителей), новые коммиты — первыми;
        результат нельзя пересортировывать по дате. ``skip`` пропускает уже
        загруженные коммиты: ``skip=len(страницы)`` возвращает следующую, более
        старую страницу того же порядка. Если коммитов больше ``limit``, у
        последних коммитов страницы родителей в ней нет: это обычная ситуация
        для потребителя (граф). Тег на коммите вне загруженной страницы не
        расширяет страницу сам по себе (решение 41): коммит появляется в истории
        после обычной догрузки «Загрузить ещё», а ``limit``/``skip`` не меняются.
        Пустая страница — коммитов нет (или ``skip`` больше всей истории).

        :raises ValueError: ``limit`` меньше 1 или ``skip`` отрицателен.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        if limit < 1:
            raise ValueError(f"History limit must be positive, got {limit}")
        if skip < 0:
            raise ValueError(f"History skip must not be negative, got {skip}")
        # На один коммит больше лимита: так видно, что страница не последняя.
        requested = self._git_repository_factory(repository.path).get_history(
            limit=limit + 1, skip=skip, **({"local_only": True} if local_only else {})
        )
        return HistoryPage(
            commits=tuple(requested[:limit]),
            has_more=len(requested) > limit,
        )

    def prepare_advanced_search(
        self, repository: Repository, filters: SearchFilters,
        *, timeout: float = DEFAULT_SEARCH_TIMEOUT_SECONDS,
    ) -> SearchQuery:
        # Validate all user fields before any ref resolution. Resolve a branch
        # only when beginning a new query; every page receives the same model.
        query = prepare_search_query(
            filters.text, author=filters.author, date_from=filters.date_from,
            date_to=filters.date_to, branch_ref=filters.branch_ref, _resolve_branch=True,
        )
        if filters.branch_ref is not None:
            git = self._git_repository_factory(repository.path)
            tip = git.resolve_branch_ref(ref=filters.branch_ref, timeout=timeout)
            query = replace(query, branch_oid=tip)
        validate_prepared_search(query)
        return query

    def search_commits(
        self,
        repository: Repository,
        *,
        query: str | SearchQuery,
        limit: int = SEARCH_RESULT_LIMIT,
        skip: int = 0,
        timeout: float = DEFAULT_SEARCH_TIMEOUT_SECONDS,
    ) -> HistoryPage:
        """Страница поиска: строка прежнего сценария или фиксированный SearchQuery (FR-HIST-13).

        Строка по-прежнему ищется по subject/body во всех ветках, тегах и HEAD.
        Подготовленный SearchQuery может дополнительно ограничить автора, даты
        коммитера и ancestry фиксированной вершины, не загруженный граф.
        ``skip`` пропускает уже показанные результаты, поэтому следующая страница
        продолжает выдачу без пропусков и повторов. ``has_more`` считается тем же
        способом, что и у истории: у порта запрашивается ``limit + 1`` коммит.

        Размер страницы задаётся ``SEARCH_RESULT_LIMIT`` и не зависит от
        пользовательской настройки ``history/limit``. Пустая страница — совпадений
        нет, в том числе в репозитории без коммитов.

        :param query: прежняя пользовательская строка или неизменяемая подготовленная пара шаблонов/границ; проверяется до Git.
        :param timeout: таймаут запроса, передаётся в порт явно (ТЗ 37.4).
        :raises InvalidSearchQueryError: запрос пуст, содержит CR/LF или слишком длинный.
        :raises ValueError: ``limit`` меньше 1 или ``skip`` отрицателен.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        if limit < 1:
            raise ValueError(f"Search limit must be positive, got {limit}")
        if skip < 0:
            raise ValueError(f"Search skip must not be negative, got {skip}")
        prepared = prepare_search_query(query) if isinstance(query, str) else query
        validate_prepared_search(prepared)
        # На один коммит больше лимита: так видно, что страница не последняя.
        requested = self._git_repository_factory(repository.path).search_commits(
            query=prepared,
            limit=limit + 1,
            skip=skip,
            timeout=timeout,
        )
        return HistoryPage(
            commits=tuple(requested[:limit]),
            has_more=len(requested) > limit,
        )

    def get_file_history(
        self,
        repository: Repository,
        *,
        start_commit_hash: str,
        path: str,
        limit: int = DEFAULT_FILE_HISTORY_LIMIT,
        skip: int = 0,
        timeout: float = DEFAULT_FILE_HISTORY_TIMEOUT_SECONDS,
    ) -> FileHistoryPage:
        """Страница истории одного файла от выбранного коммита (FR-HIST-10).

        История идёт по ancestry стартового коммита, а не по всем веткам, и не
        включает изменения рабочей директории. ``--follow`` в Infrastructure
        продолжает цепочку переименований: для rename ``path`` — имя после
        переименования, для delete — путь удалённого файла. Merge-коммит попадает
        в страницу один раз (изменение относительно первого родителя), а запись
        без определённого изменения остаётся с ``change_type=None``.

        ``--skip`` в Git не используется (ТЗ §39.5 п. 4): Infrastructure получает
        записи с начала до кумулятивного лимита ``skip + limit + 1``, а здесь
        отбрасываются первые ``skip`` записей **после** дедупликации merge-дублей.
        ``has_more`` определяется тем, что записей больше ``skip + limit``.

        Размер страницы задаётся ``DEFAULT_FILE_HISTORY_LIMIT`` и не зависит от
        пользовательской настройки ``history/limit``. Пустая страница — у файла
        нет истории в доступной части ancestry (например, путь не существует в
        стартовом коммите).

        :param start_commit_hash: коммит, в деталях которого выбран файл.
        :param path: путь файла в этом коммите (для rename — после переименования).
        :param timeout: таймаут запроса, передаётся в порт явно (ТЗ §37.4).
        :raises ValueError: ``limit`` меньше 1, ``skip`` отрицателен, путь или
            стартовый hash пуст.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        if limit < 1:
            raise ValueError(f"File history limit must be positive, got {limit}")
        if skip < 0:
            raise ValueError(f"File history skip must not be negative, got {skip}")
        if not start_commit_hash:
            raise ValueError("Start commit hash is required")
        if not path:
            raise ValueError("File history path is required")
        # Порядок страниц задаёт Application: Infrastructure всегда отдаёт записи
        # с начала до кумулятивного лимита и не использует --skip.
        requested = self._git_repository_factory(repository.path).get_file_history(
            start_commit_hash=start_commit_hash,
            path=path,
            limit=limit,
            skip=skip,
            timeout=timeout,
        )
        end = skip + limit
        return FileHistoryPage(
            entries=tuple(requested[skip:end]),
            has_more=len(requested) > end,
        )
