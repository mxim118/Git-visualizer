"""Сборка ограниченного unified patch для Partial Stage (FR-DIFF-08, ТЗ 25.5).

Модуль не запускает Git и не меняет индекс: на вход приходит уже разобранный
``FileDiff``, на выходе — текст patch для одного файла и выбранных целых hunks.
Выбор отдельных строк в 0.2.0 не поддерживается (решение 50).
"""

from collections.abc import Sequence

from git_visualizer.application.errors import PartialPatchError
from git_visualizer.domain.enums import DiffSource, PatchDirection
from git_visualizer.domain.models import DiffHunk, FileDiff, PartialPatch


def build_partial_patch(
    file_diff: FileDiff,
    hunk_indices: Sequence[int],
    *,
    direction: PatchDirection | None = None,
) -> PartialPatch:
    """Собирает patch для одного файла из выбранных целых hunks.

    Исходные заголовки файла и hunks, а также служебные строки (например,
    ``\\ No newline at end of file``) сохраняются дословно. Границы hunks не
    меняются, поэтому counts остаются исходными; перед сборкой они сверяются с
    телом hunk.

    :param file_diff: структура поддерживаемого diff.
    :param hunk_indices: индексы выбранных hunks; пустой список и повторы
        отклоняются.
    :param direction: явное направление patch; должно соответствовать источнику
        (``UNSTAGED`` → ``STAGE``, ``STAGED`` → ``UNSTAGE``). ``None`` — вывести
        направление из источника.
    :raises PartialPatchError: diff неподдерживаем, выбор некорректен или
        структура hunk несогласована.
    """
    if not file_diff.is_supported_for_partial:
        raise PartialPatchError(
            f"Partial patch is not supported for {file_diff.path!r}",
            reason=file_diff.unsupported_reason,
        )

    expected_direction = _direction_for(file_diff.source)
    if direction is not None and direction is not expected_direction:
        raise PartialPatchError(
            f"Patch direction {direction.value!r} does not match "
            f"diff source {file_diff.source.value!r}"
        )

    selected_indices = _selected_hunk_indices(file_diff, hunk_indices)
    blocks = list(file_diff.header_lines)
    for index in selected_indices:
        hunk = file_diff.hunks[index]
        _check_hunk_counts(hunk)
        blocks.append(hunk.header)
        blocks.extend(hunk.raw_lines)

    return PartialPatch(
        path=file_diff.path,
        direction=expected_direction,
        patch_text="\n".join(blocks) + "\n",
        source_fingerprint=file_diff.source_fingerprint,
    )


def _direction_for(source: DiffSource) -> PatchDirection:
    if source is DiffSource.STAGED:
        return PatchDirection.UNSTAGE
    return PatchDirection.STAGE


def _selected_hunk_indices(
    file_diff: FileDiff, hunk_indices: Sequence[int]
) -> tuple[int, ...]:
    """Проверяет выбор и возвращает уникальные индексы в порядке diff."""
    selected = tuple(hunk_indices)
    if not selected:
        raise PartialPatchError("At least one hunk must be selected")

    last_index = len(file_diff.hunks) - 1
    for index in selected:
        if (
            not isinstance(index, int)
            or isinstance(index, bool)
            or index < 0
            or index > last_index
        ):
            raise PartialPatchError(
                f"Hunk index {index!r} is out of range for {file_diff.path!r}"
            )
    if len(set(selected)) != len(selected):
        raise PartialPatchError("A hunk cannot be selected more than once")
    return tuple(sorted(selected))


def _check_hunk_counts(hunk: DiffHunk) -> None:
    """Сверяет counts заголовка с телом hunk перед сборкой patch."""
    old_count = sum(
        1 for line in hunk.raw_lines if line[:1] in (" ", "-")
    )
    new_count = sum(
        1 for line in hunk.raw_lines if line[:1] in (" ", "+")
    )
    if old_count != hunk.old_count or new_count != hunk.new_count:
        raise PartialPatchError(
            "Hunk counts do not match its body: "
            f"expected -{hunk.old_start},{hunk.old_count} "
            f"+{hunk.new_start},{hunk.new_count}, got "
            f"-{old_count} +{new_count}"
        )
