"""GUI-тесты слоя выбора hunk и его состояний (FR-CHANGES-08–10, ТЗ 24)."""

from __future__ import annotations

from git_visualizer.domain.enums import DiffLineType, DiffSource
from git_visualizer.domain.models import (
    ChangedFile,
    Diff,
    DiffHunk,
    DiffLine,
    FileDiff,
)
from git_visualizer.domain.models.diff import UNSUPPORTED_BINARY
from git_visualizer.presentation.controllers.partial_stage import (
    HunkSelection,
    PartialStageController,
)
from git_visualizer.presentation.widgets.hunk_selection_panel import (
    HunkSelectionPanel,
)


def make_hunk(number: int) -> DiffHunk:
    return DiffHunk(
        old_start=number,
        old_count=1,
        new_start=number,
        new_count=1,
        header=f"@@ -{number} +{number} @@",
        lines=(
            DiffLine(
                kind=DiffLineType.DELETION,
                content="old",
                old_line_number=number,
                new_line_number=None,
            ),
            DiffLine(
                kind=DiffLineType.ADDITION,
                content="new",
                old_line_number=None,
                new_line_number=number,
            ),
        ),
        raw_lines=("-old", "+new"),
    )


def make_file_diff(
    *,
    source: DiffSource = DiffSource.UNSTAGED,
    hunks: tuple[DiffHunk, ...] | None = None,
) -> FileDiff:
    return FileDiff(
        path="file.txt",
        source=source,
        hunks=hunks or (make_hunk(1), make_hunk(20)),
        source_fingerprint="fingerprint",
        is_supported_for_partial=True,
        header_lines=(
            "diff --git a/file.txt b/file.txt",
            "--- a/file.txt",
            "+++ b/file.txt",
        ),
    )


def test_panel_starts_disabled_until_a_hunk_is_selected(qt_app) -> None:
    panel = HunkSelectionPanel()
    requests: list[int] = []
    panel.hunk_action_requested.connect(requests.append)

    panel.show_file_diff(make_file_diff(), staged=False)

    assert panel.isVisible() is True
    assert panel.is_supported is True
    assert panel.hunk_count == 2
    assert panel.selected_hunk_index is None
    assert panel.is_action_enabled is False
    assert panel.action_text == "Stage hunk"
    assert "Выберите" in panel.status_text

    panel.combo.setCurrentIndex(1)

    assert panel.selected_hunk_index == 1
    assert panel.is_action_enabled is True
    assert "Выбран hunk 2 из 2" in panel.status_text

    panel.action_button.click()

    assert requests == [1]


def test_panel_unstage_text_and_direction(qt_app) -> None:
    panel = HunkSelectionPanel()
    requests: list[int] = []
    panel.hunk_action_requested.connect(requests.append)

    panel.show_file_diff(
        make_file_diff(source=DiffSource.STAGED), staged=True
    )
    panel.combo.setCurrentIndex(0)
    panel.action_button.click()

    assert panel.action_text == "Unstage hunk"
    assert panel.direction is not None
    assert panel.direction.value == "unstage"
    assert requests == [0]


def test_panel_shows_specific_reason_for_unsupported_diff(qt_app) -> None:
    panel = HunkSelectionPanel()
    unsupported = FileDiff(
        path="image.bin",
        source=DiffSource.UNSTAGED,
        hunks=(),
        source_fingerprint="fingerprint",
        is_supported_for_partial=False,
        unsupported_reason=UNSUPPORTED_BINARY,
    )

    panel.show_file_diff(unsupported, staged=False)

    assert panel.is_supported is False
    assert panel.hunk_count == 0
    assert panel.is_action_enabled is False
    assert "бинарный файл" in panel.status_text
    assert panel.combo.isEnabled() is False


def test_panel_without_structured_diff_shows_unavailable(qt_app) -> None:
    panel = HunkSelectionPanel()

    panel.show_unavailable("Нет hunks")

    assert panel.isVisible() is True
    assert panel.is_supported is False
    assert panel.is_action_enabled is False
    assert panel.status_text == "Нет hunks"


def test_panel_running_error_and_success_states(qt_app) -> None:
    panel = HunkSelectionPanel()
    panel.show_file_diff(make_file_diff(), staged=False)
    panel.combo.setCurrentIndex(0)

    panel.set_running()

    assert panel.is_running is True
    assert panel.is_action_enabled is False
    assert "Добавление hunk в индекс" in panel.status_text

    panel.set_error("Файл изменился. Обновите diff.")

    assert panel.is_running is False
    assert panel.is_action_enabled is False
    assert panel.status_text == "Файл изменился. Обновите diff."

    panel.set_success("Hunk 1 добавлен в индекс.")

    assert panel.is_action_enabled is True
    assert "Hunk 1 добавлен" in panel.status_text


def test_panel_clear_hides_and_resets(qt_app) -> None:
    panel = HunkSelectionPanel()
    panel.show_file_diff(make_file_diff(), staged=False)
    panel.combo.setCurrentIndex(0)

    panel.clear()

    assert panel.isHidden() is True
    assert panel.is_supported is False
    assert panel.is_action_enabled is False
    assert panel.status_text == ""


def test_controller_reports_snapshot_fingerprint_and_section(qt_app) -> None:
    panel = HunkSelectionPanel()
    controller = PartialStageController(panel)
    selections: list[HunkSelection] = []
    controller.hunk_action_requested.connect(selections.append)
    changed_file = ChangedFile(path="file.txt")
    diff = Diff(path="file.txt", text="text", partial=make_file_diff())

    controller.show_diff(changed_file, False, diff)
    panel.combo.setCurrentIndex(1)
    panel.action_button.click()

    assert len(selections) == 1
    selection = selections[0]
    assert selection.changed_file is changed_file
    assert selection.staged is False
    assert selection.hunk_index == 1
    assert selection.source_fingerprint == "fingerprint"


def test_controller_clears_and_ignores_diff_without_partial(qt_app) -> None:
    panel = HunkSelectionPanel()
    controller = PartialStageController(panel)
    selections: list[HunkSelection] = []
    controller.hunk_action_requested.connect(selections.append)

    controller.show_diff(
        ChangedFile(path="file.txt"), False, Diff(path="file.txt", text="text")
    )

    assert panel.is_supported is False
    assert "нет hunks" in panel.status_text.lower()

    controller.clear()

    assert panel.isHidden() is True
    assert controller.selection is None
    assert selections == []


def test_controller_does_not_emit_for_unselected_hunk(qt_app) -> None:
    panel = HunkSelectionPanel()
    controller = PartialStageController(panel)
    selections: list[HunkSelection] = []
    controller.hunk_action_requested.connect(selections.append)
    controller.show_diff(
        ChangedFile(path="file.txt"),
        False,
        Diff(path="file.txt", text="text", partial=make_file_diff()),
    )

    # Кнопка выключена до выбора hunk; прямой вызов сигнала не эмитит действие.
    panel.action_button.click()

    assert selections == []
