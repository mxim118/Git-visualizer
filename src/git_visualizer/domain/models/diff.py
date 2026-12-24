"""Модели diff одного файла и подготовки Partial Stage.

``Diff`` остаётся прежним результатом для read-only просмотра: текст, бинарность и
признак обрезки. Структурированные hunks живут в отдельных моделях (решение 57);
``Diff.partial`` — аддитивная ссылка на них, когда текст и структура получены из
одного вывода Git.
"""

from __future__ import annotations

import hashlib
from dataclasses import dataclass

from git_visualizer.domain.enums import DiffLineType, DiffSource, PatchDirection

# Причины, по которым Partial Stage недоступен (FR-DIFF-08, FR-CHANGES-08).
# Это стабильные коды, а не пользовательские тексты: русское пояснение выбирает
# Presentation, не вычисляя причину по содержимому diff.
UNSUPPORTED_BINARY = "binary"
UNSUPPORTED_UNTRACKED = "untracked"
UNSUPPORTED_UNMERGED = "unmerged"
UNSUPPORTED_DELETED = "deleted"
UNSUPPORTED_RENAME_OR_COPY = "rename_or_copy"
UNSUPPORTED_TYPE_CHANGED = "type_changed"
UNSUPPORTED_SUBMODULE = "submodule"
UNSUPPORTED_AMBIGUOUS = "ambiguous"
UNSUPPORTED_TRUNCATED = "truncated"
UNSUPPORTED_EMPTY = "empty"
UNSUPPORTED_UNBORN = "unborn"


def compute_source_fingerprint(
    *, path: str, source: DiffSource, text: str
) -> str:
    """Отпечаток снимка diff для проверки устаревания перед применением patch.

    Считается по параметрам запроса (путь и источник) и **полному** тексту
    вывода Git. Усечённое представление сюда не передаётся: иначе два разных
    diff с одинаковым префиксом дали бы один отпечаток.

    :param path: путь файла в том виде, в каком он передан Git.
    :param source: индекс (``STAGED``) или рабочая директория (``UNSTAGED``).
    :param text: полный вывод Git для этого запроса.
    """
    digest = hashlib.sha256()
    digest.update(b"git-visualizer-diff-v1\0")
    digest.update(source.value.encode("utf-8"))
    digest.update(b"\0")
    digest.update(path.encode("utf-8"))
    digest.update(b"\0")
    digest.update(text.encode("utf-8"))
    return digest.hexdigest()


@dataclass(frozen=True, kw_only=True)
class DiffLine:
    """Одна строка внутри hunk.

    ``content`` хранится без префикса ``+``/``-``/пробела, но с окончанием строки
    файла: для CRLF-файла последний символ — ``\\r``. Номер строки равен ``None``
    на той стороне diff, где строки нет (добавление/удаление).

    ``change_group_id`` зарезервирован для будущего выбора отдельных строк; в
    0.2.0 выбирается только hunk целиком (решение 50), поэтому значение ``None``.
    """

    kind: DiffLineType
    content: str
    old_line_number: int | None
    new_line_number: int | None
    change_group_id: int | None = None


@dataclass(frozen=True, kw_only=True)
class DiffHunk:
    """Непрерывный блок изменений с исходным заголовком ``@@``.

    ``lines`` — семантические строки для выбора hunk; ``raw_lines`` — те же строки
    вместе со служебными маркерами ``\\ No newline at end of file`` и точными
    окончаниями. Patch builder использует ``raw_lines``, чтобы не терять CRLF и
    служебные строки при повторной сборке (ТЗ 27.1).
    """

    old_start: int
    old_count: int
    new_start: int
    new_count: int
    header: str
    lines: tuple[DiffLine, ...]
    raw_lines: tuple[str, ...] = ()


@dataclass(frozen=True, kw_only=True)
class FileDiff:
    """Структура diff одного файла для выбора целых hunks.

    * ``source_fingerprint`` — отпечаток снимка (см. ``compute_source_fingerprint``);
    * ``is_supported_for_partial`` — можно ли строить частичный patch;
    * ``unsupported_reason`` — обязательный код причины, если режим отключён.
    * ``header_lines`` — исходные строки заголовка файла (``diff --git``, ``index``,
      ``---``, ``+++`` и служебные строки режимов) без завершающих ``\\n``.

    Для неподдерживаемого diff ``hunks`` пуст: частичный разбор не выполняется.
    """

    path: str
    source: DiffSource
    hunks: tuple[DiffHunk, ...]
    source_fingerprint: str
    is_supported_for_partial: bool
    unsupported_reason: str | None = None
    header_lines: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        if self.is_supported_for_partial:
            if self.unsupported_reason is not None:
                raise ValueError(
                    "Supported file diff must not have an unsupported reason"
                )
            if not self.hunks:
                raise ValueError("Supported file diff must contain at least one hunk")
            if not self.header_lines:
                raise ValueError("Supported file diff must keep its file headers")
        elif not self.unsupported_reason:
            raise ValueError(
                "Unsupported file diff must explain why partial mode is disabled"
            )


@dataclass(frozen=True, kw_only=True)
class PartialPatch:
    """Ограниченный unified patch для одного файла и выбранных целых hunks.

    ``direction`` говорит, как patch применяется к индексу: ``STAGE`` — прямо,
    ``UNSTAGE`` — с ``--reverse`` (ТЗ 25.5). Патч всегда связан с конкретным
    снимком diff через ``source_fingerprint``.
    """

    path: str
    direction: PatchDirection
    patch_text: str
    source_fingerprint: str


@dataclass(frozen=True, kw_only=True)
class SideCell:
    number: int
    text: str
    kind: DiffLineType
    no_final_lf: bool = False


@dataclass(frozen=True, kw_only=True)
class SideRow:
    left: SideCell | None = None
    right: SideCell | None = None
    hunk: str | None = None


@dataclass(frozen=True, kw_only=True)
class SideBySide:
    base_oid: str | None
    target_oid: str
    old_path: str | None
    new_path: str | None
    rows: tuple[SideRow, ...] = ()
    reason: str | None = None


@dataclass(frozen=True, kw_only=True)
class Diff:
    """Результат сравнения одного файла; хранит текст в формате unified diff.

    Unified остаётся исходным текстом. Для исторического просмотра Application
    может дополнительно подготовить строки двух колонок из того же вывода.

    * ``is_binary`` — текстовый diff недоступен (``text`` пустой);
    * ``is_truncated`` — текст обрезан из-за большого размера;
    * ``base_commit_hash`` — база сравнения: родитель (для merge-коммита интерфейс
      обязан показать, какой именно) либо hash A для сравнения двух деревьев A/B.
      ``None`` — для diff рабочей директории и для root-коммита (сравнение с
      пустым деревом).
    * ``partial`` — структура hunks для Partial Stage, если она получена из того же
      вывода Git, что и ``text``. Для обычного просмотра коммита остаётся ``None``.
    * ``side_by_side`` — только историческая проекция либо причина её недоступности;
      не содержит patch и не используется для staging.
    """

    path: str
    text: str
    old_path: str | None = None
    is_binary: bool = False
    is_truncated: bool = False
    base_commit_hash: str | None = None
    partial: FileDiff | None = None
    side_by_side: SideBySide | None = None
