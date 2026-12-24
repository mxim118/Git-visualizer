"""Подготовленный запрос поиска коммитов по сообщениям (FR-HIST-09).

Запрос — значение между слоями: Application проверяет пользовательский ввод и
формирует шаблон для ``git log --grep``, Infrastructure только подставляет
готовые значения в argv и не толкует пользовательский текст как выражение.
Модель неизменяемая и не зависит от Qt и ``subprocess``.
"""

from dataclasses import dataclass
from datetime import date


@dataclass(frozen=True, kw_only=True)
class SearchQuery:
    """Буквальный запрос поиска и готовый шаблон для ``--grep``.

    ``text`` — нормализованный пользовательский текст (внешние пробелы удалены,
    внутренние сохранены). Он же используется Presentation для фрагмента
    совпадения, поэтому не содержит служебного экранирования.

    ``pattern`` — шаблон, который передаётся одним аргументом ``--grep=<pattern>``:

    * для ASCII-запроса — сам ``text`` (литеральный поиск через ``--fixed-strings``);
    * для запроса с не-ASCII символами — PCRE-литерал ``\\Q<text>\\E``: на Git 2.23
      сочетание ``--fixed-strings --regexp-ignore-case`` не находит кириллицу в
      другом регистре (решение 66).

    ``is_regexp`` — какой режим Grep использовать: ``True`` — ``--perl-regexp``
    (шаблон уже литерально экранирован), ``False`` — ``--fixed-strings``.
    Пользовательский ввод никогда не передаётся как произвольное выражение:
    режим и экранирование выбирает Application. Автор — второй литеральный
    фильтр в том же режиме; since/until — фиксированные включительные Unix-секунды
    коммитера, branch_oid — зафиксированная доступная вершина, а branch_ref и
    исходные даты — подписи результата, не переопределяемые при пагинации.
    """

    text: str
    pattern: str
    is_regexp: bool
    author: str = ""
    author_pattern: str = ""
    since: int | None = None  # inclusive Unix seconds (committer date)
    until: int | None = None
    branch_oid: str | None = None
    branch_ref: str | None = None
    date_from: date | None = None  # original local calendar date, for display
    date_to: date | None = None

    @property
    def advanced(self) -> bool:
        return bool(self.author or self.since is not None or self.until is not None or self.branch_oid)


@dataclass(frozen=True, kw_only=True)
class SearchFilters:
    """Raw optional controls before Application prepares literals and fixes a tip."""
    text: str = ""
    author: str = ""
    date_from: date | None = None
    date_to: date | None = None
    branch_ref: str | None = None
