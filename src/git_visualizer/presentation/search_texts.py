"""Русские тексты и чистые помощники окна поиска коммитов (FR-HIST-09).

Здесь же формируется фрагмент совпадения строки результата: subject, если запрос
найден в нём, иначе первая строка body с совпадением. Дополнительный Git-вызов
для этого не нужен — ``Commit`` уже содержит полное сообщение.
"""

from __future__ import annotations
from git_visualizer.localization import tr

from git_visualizer.application.errors import (
    SEARCH_QUERY_EMPTY,
    SEARCH_QUERY_MULTILINE,
    SEARCH_QUERY_TOO_LONG,
    SEARCH_QUERY_NUL,
    SEARCH_QUERY_DATES,
    SEARCH_QUERY_BRANCH,
    InvalidSearchQueryError,
)
from git_visualizer.domain.models import Commit
from git_visualizer.domain.models.search import SearchQuery

# Состояние до первого поиска: запрос можно восстановить, но результат ещё не
# запрашивался (в том числе после повторного открытия окна).
SEARCH_INITIAL_HINT = (
    "Введите текст сообщения коммита и нажмите «Найти»: поиск идёт по subject и "
    "body всей доступной истории без учёта регистра. Автор, даты и ветка — в «Фильтры»."
)
SEARCH_LOADING_TEXT = "Поиск по сообщениям коммитов…"
SEARCH_LOADING_MORE_TEXT = "Загрузка следующих результатов…"
SEARCH_REVEALING_TEXT = "Показ коммита на графе…"
SEARCH_EMPTY_HINT = "Введите запрос поиска."


def search_query_error_text(error: InvalidSearchQueryError) -> str:
    """Понятный русский текст отказа Application до запуска Git."""
    if error.reason == SEARCH_QUERY_MULTILINE:
        return (
            tr('Запрос поиска должен быть одной строкой: переводы строк и возврат каретки не допускаются.')
        )
    if error.reason == SEARCH_QUERY_TOO_LONG:
        limit = error.max_length
        suffix = tr(' не более {0} символов', limit) if limit is not None else tr(' короче')
        return tr('Запрос поиска слишком длинный: допустимо{0}.', suffix)
    if error.reason == SEARCH_QUERY_EMPTY:
        return tr('Введите запрос или выберите хотя бы один фильтр.')
    if error.reason == SEARCH_QUERY_NUL:
        return tr('Запрос не должен содержать NUL.')
    if error.reason == SEARCH_QUERY_DATES:
        return tr('Недопустимый диапазон дат: «С» не позже «По», даты должны быть допустимы для локального календаря и Git.')
    if error.reason == SEARCH_QUERY_BRANCH:
        return tr('Выберите доступную ветку из списка. При необходимости обновите историю.')
    return tr('Запрос поиска недопустим. Измените его и повторите.')


def search_empty_text(query: str) -> str:
    """Пустое состояние результатов."""
    return tr('По запросу «{0}» ничего не найдено.', query)


def search_results_status(count: int, *, has_more: bool) -> str:
    """Строка состояния результатов: сколько найдено и есть ли ещё."""
    if count == 0:
        return tr('Ничего не найдено.')
    suffix = tr(' Показаны не все: нажмите «Загрузить ещё».') if has_more else ""
    return tr('Найдено коммитов: {0}.{1}', count, suffix)


def search_match_preview(commit: Commit, query: str) -> str:
    """Строка, по которой коммит попал в выдачу (ТЗ 39.1 п. 13).

    Если запрос найден в subject, возвращается subject. Иначе берётся первая
    строка body, содержащая запрос, — целиком, без дополнительных Git-вызовов.
    Сравнение регистронезависимое (``casefold`` работает и для кириллицы). Если
    ни одна строка не совпала (например, запрос состоял только из внешних
    пробелов), возвращается subject: строка результата не остаётся пустой.
    """
    needle = query.strip().casefold()
    if not needle:
        return commit.subject
    if needle in commit.subject.casefold():
        return commit.subject
    for raw_line in commit.body.split("\n"):
        line = raw_line.rstrip("\r")
        if needle in line.casefold():
            return line
    return commit.subject


def format_commit_date(commit: Commit, *, committer: bool = False) -> str:
    """Дата автора для строки результата (как в деталях коммита)."""
    value = commit.committed_at if committer else commit.authored_at
    if value.tzinfo is None:
        return value.strftime("%d.%m.%Y %H:%M")
    return value.strftime("%d.%m.%Y %H:%M %z")


SEARCH_DATES_WARNING = (
    "Даты по времени коммитера, календарные по времени компьютера. "
    "При нарушенной хронологии предков Git может пропустить совпадения с фильтром «С»."
)


def advanced_search_summary(query: SearchQuery) -> str:
    fields = []
    if query.text:
        fields.append(tr('сообщение: {0}', query.text))
    if query.author:
        fields.append(tr('автор: {0}', query.author))
    if query.date_from is not None:
        fields.append(tr('с {0:%d.%m.%Y}', query.date_from))
    if query.date_to is not None:
        fields.append(tr('по {0:%d.%m.%Y}', query.date_to))
    if (query.since is not None or query.until is not None) and query.date_from is None and query.date_to is None:
        fields.append(tr('даты коммитера'))
    if query.branch_oid:
        fields.append(tr('ветка: {0} ({1})', query.branch_ref or query.branch_oid, query.branch_oid[:12]))
    return tr('Фильтры результата: ') + "; ".join(fields)


def search_reveal_progress_text(loaded: int) -> str:
    """Прогресс перехода к коммиту в строке состояния (FR-GRAPH-13 п. 9)."""
    return tr('Загрузка истории: загружено {0} коммитов…', loaded)


def search_reveal_success_text(short_hash: str) -> str:
    return tr('Коммит {0} показан на графе.', short_hash)


def search_reveal_exhausted_text(short_hash: str) -> str:
    """История закончилась, а коммит в ней не найден."""
    return (
        tr('Коммит {0} не найден в доступной истории: возможно, refs изменились после поиска. Искусственный узел не создаётся — обновите историю и повторите поиск.', short_hash)
    )


def search_reveal_stale_text(short_hash: str) -> str:
    """Очередная страница не добавила коммитов: история изменилась снаружи."""
    return (
        tr('Не удалось показать коммит {0}: история изменилась снаружи. Обновите историю и повторите поиск.', short_hash)
    )


def search_reveal_failed_text(short_hash: str) -> str:
    return (
        tr('Не удалось загрузить историю до коммита {0}. Коммит не показан.', short_hash)
    )
