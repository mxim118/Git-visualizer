"""Русские тексты и чистые помощники окна поиска коммитов (FR-HIST-09).

Здесь же формируется фрагмент совпадения строки результата: subject, если запрос
найден в нём, иначе первая строка body с совпадением. Дополнительный Git-вызов
для этого не нужен — ``Commit`` уже содержит полное сообщение.
"""

from __future__ import annotations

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
            "Запрос поиска должен быть одной строкой: переводы строк и возврат "
            "каретки не допускаются."
        )
    if error.reason == SEARCH_QUERY_TOO_LONG:
        limit = error.max_length
        suffix = f" не более {limit} символов" if limit is not None else " короче"
        return f"Запрос поиска слишком длинный: допустимо{suffix}."
    if error.reason == SEARCH_QUERY_EMPTY:
        return "Введите запрос или выберите хотя бы один фильтр."
    if error.reason == SEARCH_QUERY_NUL:
        return "Запрос не должен содержать NUL."
    if error.reason == SEARCH_QUERY_DATES:
        return "Недопустимый диапазон дат: «С» не позже «По», даты должны быть допустимы для локального календаря и Git."
    if error.reason == SEARCH_QUERY_BRANCH:
        return "Выберите доступную ветку из списка. При необходимости обновите историю."
    return "Запрос поиска недопустим. Измените его и повторите."


def search_empty_text(query: str) -> str:
    """Пустое состояние результатов."""
    return f"По запросу «{query}» ничего не найдено."


def search_results_status(count: int, *, has_more: bool) -> str:
    """Строка состояния результатов: сколько найдено и есть ли ещё."""
    if count == 0:
        return "Ничего не найдено."
    suffix = " Показаны не все: нажмите «Загрузить ещё»." if has_more else ""
    return f"Найдено коммитов: {count}.{suffix}"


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
        fields.append(f"сообщение: {query.text}")
    if query.author:
        fields.append(f"автор: {query.author}")
    if query.date_from is not None:
        fields.append(f"с {query.date_from:%d.%m.%Y}")
    if query.date_to is not None:
        fields.append(f"по {query.date_to:%d.%m.%Y}")
    if (query.since is not None or query.until is not None) and query.date_from is None and query.date_to is None:
        fields.append("даты коммитера")
    if query.branch_oid:
        fields.append(f"ветка: {query.branch_ref or query.branch_oid} ({query.branch_oid[:12]})")
    return "Фильтры результата: " + "; ".join(fields)


def search_reveal_progress_text(loaded: int) -> str:
    """Прогресс перехода к коммиту в строке состояния (FR-GRAPH-13 п. 9)."""
    return f"Загрузка истории: загружено {loaded} коммитов…"


def search_reveal_success_text(short_hash: str) -> str:
    return f"Коммит {short_hash} показан на графе."


def search_reveal_exhausted_text(short_hash: str) -> str:
    """История закончилась, а коммит в ней не найден."""
    return (
        f"Коммит {short_hash} не найден в доступной истории: возможно, refs "
        "изменились после поиска. Искусственный узел не создаётся — обновите "
        "историю и повторите поиск."
    )


def search_reveal_stale_text(short_hash: str) -> str:
    """Очередная страница не добавила коммитов: история изменилась снаружи."""
    return (
        f"Не удалось показать коммит {short_hash}: история изменилась снаружи. "
        "Обновите историю и повторите поиск."
    )


def search_reveal_failed_text(short_hash: str) -> str:
    return (
        f"Не удалось загрузить историю до коммита {short_hash}. "
        "Коммит не показан."
    )
