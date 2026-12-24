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

from dataclasses import dataclass

from git_visualizer.application.errors import (
    SEARCH_QUERY_EMPTY,
    SEARCH_QUERY_MULTILINE,
    SEARCH_QUERY_TOO_LONG,
    InvalidSearchQueryError,
)
from git_visualizer.domain.models.reflog import ReflogEntry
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


def prepare_search_query(query: str) -> SearchQuery:
    """Проверяет запрос поиска и готовит литеральный шаблон для ``--grep``.

    Правила ТЗ 39.1:

    * CR/LF запрещены: запрос сопоставляется в пределах одной строки сообщения;
    * ведущие и завершающие пробелы удаляются, внутренние сохраняются;
    * пустой или пробельный запрос отклоняется до запуска Git;
    * длина больше ``MAX_SEARCH_QUERY_LENGTH`` отклоняется до запуска Git;
    * ASCII-запрос ищется литерально (``--fixed-strings``), а запрос с не-ASCII
      символами — PCRE-литералом ``\\Q...\\E`` (``--perl-regexp``), потому что на
      Git 2.23 ``--fixed-strings --regexp-ignore-case`` не находит кириллицу в
      другом регистре (решение 66).

    Пользовательский текст ни в одной ветке не становится произвольным
    регулярным выражением: в PCRE он попадает только между ``\\Q`` и ``\\E``.

    :raises InvalidSearchQueryError: запрос пуст, содержит CR/LF или слишком длинный.
    """
    if "\r" in query or "\n" in query:
        raise InvalidSearchQueryError(SEARCH_QUERY_MULTILINE)
    text = query.strip()
    if not text:
        raise InvalidSearchQueryError(SEARCH_QUERY_EMPTY)
    if len(text) > MAX_SEARCH_QUERY_LENGTH:
        raise InvalidSearchQueryError(
            SEARCH_QUERY_TOO_LONG, max_length=MAX_SEARCH_QUERY_LENGTH
        )
    if text.isascii():
        return SearchQuery(text=text, pattern=text, is_regexp=False)
    return SearchQuery(text=text, pattern=_pcre_literal(text), is_regexp=True)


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

    def search_commits(
        self,
        repository: Repository,
        *,
        query: str,
        limit: int = SEARCH_RESULT_LIMIT,
        skip: int = 0,
        timeout: float = DEFAULT_SEARCH_TIMEOUT_SECONDS,
    ) -> HistoryPage:
        """Страница коммитов, сообщение которых содержит ``query`` (FR-HIST-09).

        Поиск идёт по полному сообщению (subject и body), без учёта регистра и по
        буквальной подстроке, во всей доступной истории локальных веток,
        remote-tracking веток, тегов и ``HEAD`` — не только по загруженному графу.
        ``skip`` пропускает уже показанные результаты, поэтому следующая страница
        продолжает выдачу без пропусков и повторов. ``has_more`` считается тем же
        способом, что и у истории: у порта запрашивается ``limit + 1`` коммит.

        Размер страницы задаётся ``SEARCH_RESULT_LIMIT`` и не зависит от
        пользовательской настройки ``history/limit``. Пустая страница — совпадений
        нет, в том числе в репозитории без коммитов.

        :param query: пользовательский ввод; проверяется до запуска Git.
        :param timeout: таймаут запроса, передаётся в порт явно (ТЗ 37.4).
        :raises InvalidSearchQueryError: запрос пуст, содержит CR/LF или слишком длинный.
        :raises ValueError: ``limit`` меньше 1 или ``skip`` отрицателен.
        :raises GitError: ошибка запуска или выполнения Git (пробрасывается без изменений).
        """
        if limit < 1:
            raise ValueError(f"Search limit must be positive, got {limit}")
        if skip < 0:
            raise ValueError(f"Search skip must not be negative, got {skip}")
        prepared = prepare_search_query(query)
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
