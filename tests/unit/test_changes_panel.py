"""GUI-тесты панели Changes: секции, пустые состояния и обновление."""

from __future__ import annotations

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest

from git_visualizer.domain.enums import ConflictType, FileChangeType
from git_visualizer.domain.models import ChangedFile
from git_visualizer.domain.models.operation import (
    GitOperationKind,
    GitOperationState,
)
from git_visualizer.presentation.widgets.changes_panel import (
    ChangesPanel,
    discard_confirmation,
    scope_details,
    scope_summary,
)

CHANGES = (
    ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),
    ChangedFile(path="unstaged.txt", unstaged_change=FileChangeType.MODIFIED),
    ChangedFile(
        path="both.txt",
        staged_change=FileChangeType.MODIFIED,
        unstaged_change=FileChangeType.MODIFIED,
    ),
    ChangedFile(
        path="renamed.txt",
        old_path="old.txt",
        staged_change=FileChangeType.RENAMED,
    ),
    ChangedFile(path="untracked.txt", is_untracked=True),
    ChangedFile(path="conflict.txt", is_conflicted=True),
)


def test_sections_are_split_and_statuses_are_visible(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)

    assert [change.path for change in panel.unstaged_files] == [
        "unstaged.txt",
        "both.txt",
        "untracked.txt",
        "conflict.txt",
    ]
    assert [change.path for change in panel.staged_files] == [
        "staged.txt",
        "both.txt",
        "renamed.txt",
    ]
    assert panel.unstaged_group.title() == "Unstaged (4)"
    assert panel.staged_group.title() == "Staged (3)"
    assert "Вне индекса: 4" in panel.status_label.text()
    assert "В индексе: 3" in panel.status_label.text()

    unstaged_tree = panel.unstaged_tree
    staged_tree = panel.staged_tree
    assert [unstaged_tree.topLevelItem(index).text(0) for index in range(4)] == [
        "unstaged.txt",
        "both.txt",
        "untracked.txt",
        "conflict.txt",
    ]
    assert unstaged_tree.topLevelItem(0).text(1) == "изменён"
    assert unstaged_tree.topLevelItem(2).text(1) == "не отслеживается"
    assert unstaged_tree.topLevelItem(3).text(1) == "конфликт"
    assert staged_tree.topLevelItem(0).text(1) == "добавлен"
    assert staged_tree.topLevelItem(2).text(0) == "old.txt → renamed.txt"
    assert staged_tree.topLevelItem(2).text(1) == "переименован"

    # Файл с двумя изменениями присутствует в обеих секциях, статусы различаются.
    assert "both.txt" in [
        unstaged_tree.topLevelItem(index).text(0) for index in range(4)
    ]
    assert "both.txt" in [
        staged_tree.topLevelItem(index).text(0) for index in range(3)
    ]
    staged_color = staged_tree.topLevelItem(0).foreground(1).color().name()
    unstaged_color = unstaged_tree.topLevelItem(0).foreground(1).color().name()
    assert staged_color != unstaged_color
    assert staged_tree.topLevelItem(1).foreground(1).color().name() == staged_color
    assert unstaged_tree.topLevelItem(1).foreground(1).color().name() == unstaged_color
    # Встроенного diff больше нет: diff открывается панелью поверх окна.
    assert not hasattr(panel, "diff_view")
    assert panel.splitter.count() == 2


def test_selection_reports_file_and_section_and_clears_other_list(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    selected: list[tuple[ChangedFile, bool]] = []
    panel.file_selected.connect(lambda change, staged: selected.append((change, staged)))

    panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(1))

    assert selected == [(CHANGES[2], True)]
    assert panel.selected_file is CHANGES[2]
    assert panel.selected_is_staged is True
    assert panel.unstaged_tree.currentItem() is None

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(1))

    assert selected[-1] == (CHANGES[2], False)
    assert panel.selected_is_staged is False
    assert panel.staged_tree.currentItem() is None


def test_clear_selection_allows_selecting_the_same_file_again(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    selected: list[tuple[ChangedFile, bool]] = []
    panel.file_selected.connect(lambda change, staged: selected.append((change, staged)))

    item = panel.unstaged_tree.topLevelItem(0)
    panel.unstaged_tree.setCurrentItem(item)
    assert len(selected) == 1

    panel.clear_selection()
    assert panel.selected_file is None
    assert panel.unstaged_tree.currentItem() is None

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
    assert len(selected) == 2
    assert selected[-1] == (CHANGES[1], False)


def test_empty_state_is_shown_after_loading_without_changes(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(())

    assert panel.changes == ()
    assert panel.is_clean
    assert panel.status_label.text() == "Изменений нет — рабочая директория чиста."
    assert panel.unstaged_group.title() == "Unstaged (0)"
    assert panel.staged_group.title() == "Staged (0)"
    for tree, text in (
        (panel.unstaged_tree, "Нет незакоммиченных изменений"),
        (panel.staged_tree, "Нет файлов в индексе"),
    ):
        assert tree.topLevelItemCount() == 1
        assert tree.topLevelItem(0).text(0) == text
        assert tree.topLevelItem(0).flags() == Qt.ItemFlag.NoItemFlags
    assert panel.refresh_button.isEnabled()


def test_loading_and_error_states_are_explicit(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)

    panel.set_loading()

    assert panel.changes == ()
    assert panel.status_label.text() == "Загрузка изменений…"
    assert panel.unstaged_tree.topLevelItem(0).text(0) == "Загрузка изменений…"
    assert panel.unstaged_group.title() == "Unstaged"
    assert panel.refresh_button.isEnabled() is False

    panel.set_error("Не удалось загрузить изменения.")

    assert panel.status_label.text() == "Не удалось загрузить изменения."
    assert panel.unstaged_tree.topLevelItem(0).text(0) == "Не удалось загрузить"
    assert panel.refresh_button.isEnabled() is True


def test_clear_returns_to_not_loaded_state(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)

    panel.clear()

    assert panel.changes == ()
    assert panel.status_label.text() == "Изменения не загружены"
    assert panel.unstaged_tree.topLevelItemCount() == 1
    assert panel.selected_file is None


def test_untracked_selection_is_reported_without_diff(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    selected: list[tuple[ChangedFile, bool]] = []
    panel.file_selected.connect(lambda change, staged: selected.append((change, staged)))

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(2))

    # Diff панель не запрашивает: неотслеживаемый файл открывается пояснением
    # в DiffOverlay, а панель лишь сообщает выбор.
    assert selected == [(CHANGES[4], False)]
    assert panel.selected_file is CHANGES[4]


def test_refresh_button_requests_status_reload(qt_app) -> None:
    panel = ChangesPanel()
    requests: list[bool] = []
    panel.refresh_requested.connect(lambda: requests.append(True))

    panel.refresh_button.click()

    assert requests == [True]


# --- Stage/Unstage: доступность кнопок и сигналы ---


def test_actions_are_disabled_until_changes_are_loaded(qt_app) -> None:
    panel = ChangesPanel()

    for button in (
        panel.diff_button,
        panel.stage_button,
        panel.unstage_button,
        panel.stage_all_button,
        panel.unstage_all_button,
        panel.discard_button,
        panel.commit_button,
    ):
        assert not button.isEnabled()


def test_diff_button_requires_selection_and_emits_request(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    requests: list[tuple[ChangedFile, bool]] = []
    panel.diff_requested.connect(
        lambda change, staged: requests.append((change, staged))
    )

    assert not panel.diff_button.isEnabled()
    panel.diff_button.click()
    assert requests == []

    panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(0))
    assert panel.diff_button.isEnabled()
    panel.diff_button.click()

    assert requests == [(CHANGES[0], True)]


def test_selected_unstaged_file_can_be_staged(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    stage_requests: list[tuple[ChangedFile, ...]] = []
    panel.stage_requested.connect(stage_requests.append)

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))

    assert panel.stage_button.isEnabled()
    assert not panel.unstage_button.isEnabled()
    panel.stage_button.click()

    assert stage_requests == [(CHANGES[1],)]


def test_selected_staged_file_can_be_unstaged(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    unstage_requests: list[tuple[ChangedFile, ...]] = []
    panel.unstage_requested.connect(unstage_requests.append)

    panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(0))

    assert panel.unstage_button.isEnabled()
    assert not panel.stage_button.isEnabled()
    panel.unstage_button.click()

    assert unstage_requests == [(CHANGES[0],)]


def test_multiple_selection_stages_only_selected_files_and_disables_diff(
    qt_app,
) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    stage_requests: list[tuple[ChangedFile, ...]] = []
    panel.stage_requested.connect(stage_requests.append)

    tree = panel.unstaged_tree
    tree.setCurrentItem(tree.topLevelItem(0))
    tree.topLevelItem(1).setSelected(True)

    # В Unstaged: unstaged.txt, both.txt, ...
    assert panel.selected_files == (CHANGES[1], CHANGES[2])
    assert not panel.diff_button.isEnabled()
    assert panel.stage_button.isEnabled()

    panel.stage_button.click()

    assert stage_requests == [(CHANGES[1], CHANGES[2])]


def test_multiple_selection_unstages_only_selected_files(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    unstage_requests: list[tuple[ChangedFile, ...]] = []
    panel.unstage_requested.connect(unstage_requests.append)

    tree = panel.staged_tree
    tree.setCurrentItem(tree.topLevelItem(0))
    tree.topLevelItem(2).setSelected(True)

    assert panel.selected_files == (CHANGES[0], CHANGES[3])
    assert not panel.diff_button.isEnabled()

    panel.unstage_button.click()

    assert unstage_requests == [(CHANGES[0], CHANGES[3])]


def test_multiple_selection_discards_only_selected_files(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    requests: list[tuple[ChangedFile, ...]] = []
    panel.discard_requested.connect(requests.append)

    tree = panel.unstaged_tree
    tree.setCurrentItem(tree.topLevelItem(0))
    tree.topLevelItem(1).setSelected(True)

    assert panel.discard_button.isEnabled()
    panel.discard_button.click()

    assert requests == [(CHANGES[1], CHANGES[2])]


def test_shift_arrow_extends_selection_and_disables_diff(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    panel.resize(900, 500)
    panel.show()
    tree = panel.unstaged_tree
    tree.setFocus()
    tree.setCurrentItem(tree.topLevelItem(0))
    qt_app.processEvents()

    QTest.keyClick(
        tree, Qt.Key.Key_Down, Qt.KeyboardModifier.ShiftModifier
    )
    qt_app.processEvents()

    assert [change.path for change in panel.selected_files] == [
        "unstaged.txt",
        "both.txt",
    ]
    assert panel.selected_file is CHANGES[2]
    assert not panel.diff_button.isEnabled()
    panel.close()


def test_conflicted_and_untracked_files_have_expected_stage_availability(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)

    # Индексы в списке Unstaged: unstaged.txt, both.txt, untracked.txt, conflict.txt.
    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(1))
    assert panel.selected_file is CHANGES[2]
    assert panel.stage_button.isEnabled()

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(2))
    assert panel.selected_file is CHANGES[4]
    assert panel.stage_button.isEnabled()

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(3))
    assert panel.selected_file is CHANGES[5]
    assert not panel.stage_button.isEnabled()
    # Stage All доступен: другие файлы добавить можно, конфликт будет пропущен.
    assert panel.stage_all_button.isEnabled()


def test_stage_all_and_unstage_all_emit_requests(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    requests: list[str] = []
    panel.stage_all_requested.connect(lambda: requests.append("stage"))
    panel.unstage_all_requested.connect(lambda: requests.append("unstage"))

    assert panel.stage_all_button.isEnabled()
    assert panel.unstage_all_button.isEnabled()
    panel.stage_all_button.click()
    panel.unstage_all_button.click()

    assert requests == ["stage", "unstage"]


def test_bulk_actions_are_disabled_without_matching_files(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes((ChangedFile(path="conflict.txt", is_conflicted=True),))

    assert not panel.stage_all_button.isEnabled()
    assert not panel.unstage_all_button.isEnabled()


def test_busy_state_disables_all_actions(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
    assert panel.stage_button.isEnabled()
    assert panel.discard_button.isEnabled()
    assert panel.commit_button.isEnabled()

    panel.set_busy(True)

    assert not panel.diff_button.isEnabled()
    assert not panel.stage_button.isEnabled()
    assert not panel.stage_all_button.isEnabled()
    assert not panel.unstage_all_button.isEnabled()
    assert not panel.discard_button.isEnabled()
    assert not panel.commit_button.isEnabled()
    assert "операция" in panel.commit_button.toolTip()

    panel.set_busy(False)

    assert panel.diff_button.isEnabled()
    assert panel.stage_button.isEnabled()
    assert panel.stage_all_button.isEnabled()
    assert panel.discard_button.isEnabled()
    assert panel.commit_button.isEnabled()


def test_select_file_switches_section_and_reports_selection(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    selected: list[tuple[ChangedFile, bool]] = []
    panel.file_selected.connect(lambda change, staged: selected.append((change, staged)))

    assert panel.select_file("both.txt", staged=True) is True
    assert selected == [(CHANGES[2], True)]
    assert panel.selected_is_staged is True

    assert panel.select_file("пропавший.txt", staged=False) is False


def test_scope_summary_and_details_show_categories_and_paths() -> None:
    files = (
        ChangedFile(path="изменённый файл.txt", unstaged_change=FileChangeType.MODIFIED),
        ChangedFile(path="удалённый.txt", unstaged_change=FileChangeType.DELETED),
        ChangedFile(path="новый.txt", is_untracked=True),
    )

    summary = scope_summary(files, staged=False)

    assert "Всего файлов: 3" in summary
    assert "изменённые: 1" in summary
    assert "удалённые: 1" in summary
    assert "не отслеживаются: 1" in summary
    details = scope_details(files, staged=False)
    assert "изменён: изменённый файл.txt" in details
    assert "не отслеживается: новый.txt" in details

    staged_summary = scope_summary(CHANGES[3:4], staged=True)
    assert "добавленные: 0" not in staged_summary
    assert "переименованные: 1" in staged_summary


# --- кнопка Commit (сообщение вводится в отдельном окне MainWindow) ---


def test_commit_button_requires_staged_changes(qt_app) -> None:
    panel = ChangesPanel()

    assert not panel.commit_button.isEnabled()
    assert "не загружены" in panel.commit_button.toolTip()

    panel.set_changes(
        (ChangedFile(path="unstaged.txt", unstaged_change=FileChangeType.MODIFIED),)
    )

    # Только unstaged-файлов недостаточно: коммит создаётся только из индекса.
    assert not panel.commit_button.isEnabled()
    assert "Нет staged-изменений" in panel.commit_button.toolTip()
    assert "добавьте файлы в индекс" in panel.commit_button.toolTip()

    panel.set_changes(
        (ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),)
    )
    assert panel.commit_button.isEnabled()
    assert "staged changes" in panel.commit_button.toolTip()

    panel.set_busy(True)
    assert not panel.commit_button.isEnabled()
    assert "операция" in panel.commit_button.toolTip()

    panel.set_busy(False)
    assert panel.commit_button.isEnabled()


def test_commit_button_emits_request_only_when_enabled(qt_app) -> None:
    panel = ChangesPanel()
    requests: list[bool] = []
    panel.commit_requested.connect(lambda: requests.append(True))

    panel.commit_button.click()
    assert requests == []

    panel.set_changes(
        (ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),)
    )
    panel.commit_button.click()

    assert requests == [True]


def test_commit_button_is_next_to_diff_in_header(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    panel.resize(1000, 400)
    panel.show()
    qt_app.processEvents()

    assert panel.commit_button.text() == "Commit"
    assert panel.diff_button.text() == "Diff"
    assert panel.commit_button.x() > panel.diff_button.x()
    assert panel.commit_button.geometry().center().y() == (
        panel.diff_button.geometry().center().y()
    )
    panel.close()


def test_commit_becomes_unavailable_when_staged_files_disappear(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(
        (ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),)
    )
    assert panel.commit_button.isEnabled()

    panel.set_changes(
        (ChangedFile(path="staged.txt", unstaged_change=FileChangeType.MODIFIED),)
    )

    assert not panel.commit_button.isEnabled()
    assert "Нет staged-изменений" in panel.commit_button.toolTip()


def test_clear_disables_commit_button(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(
        (ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),)
    )
    assert panel.commit_button.isEnabled()

    panel.clear()

    assert not panel.commit_button.isEnabled()


# --- Discard Changes: кнопка выбранного файла и подтверждение ---


def test_discard_button_works_for_both_sections_and_emits_request(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    requests: list[tuple[ChangedFile, ...]] = []
    panel.discard_requested.connect(requests.append)

    assert panel.discard_button.text() == "Discard Changes"
    assert not panel.discard_button.isEnabled()
    # Кнопка одна (в заголовке), а не по кнопке в каждой секции.
    assert not hasattr(panel, "staged_discard_button")

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
    assert panel.discard_button.isEnabled()
    panel.discard_button.click()
    assert requests == [(CHANGES[1],)]

    panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(0))
    assert panel.discard_button.isEnabled()
    panel.discard_button.click()
    assert requests == [(CHANGES[1],), (CHANGES[0],)]


def test_discard_is_available_for_untracked_but_not_conflicted_file(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    requests: list[tuple[ChangedFile, ...]] = []
    panel.discard_requested.connect(requests.append)

    # Unstaged: unstaged.txt, both.txt, untracked.txt, conflict.txt.
    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(2))
    assert panel.selected_file is CHANGES[4]
    assert panel.discard_button.isEnabled()

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(3))
    assert panel.selected_file is CHANGES[5]
    # Конфликт не «отменяется»: это было бы разрешение конфликта (вне MVP).
    assert not panel.discard_button.isEnabled()
    panel.discard_button.click()
    assert requests == []


def test_discard_button_is_left_of_diff_and_commit_in_header(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    panel.resize(1400, 400)
    panel.show()
    qt_app.processEvents()

    assert panel.discard_button.x() < panel.diff_button.x()
    assert panel.discard_button.x() < panel.commit_button.x()
    assert panel.discard_button.geometry().center().y() == (
        panel.diff_button.geometry().center().y()
    )
    assert panel.discard_button.geometry().center().y() == (
        panel.commit_button.geometry().center().y()
    )
    panel.close()


def test_discard_confirmation_for_tracked_file_is_irreversible() -> None:
    tracked = ChangedFile(
        path="src/файл.py", unstaged_change=FileChangeType.MODIFIED
    )

    confirmation = discard_confirmation(tracked, has_head=True)

    assert confirmation.title == "Discard Changes"
    assert "src/файл.py" in confirmation.question
    assert "необратима" in confirmation.warning
    assert "HEAD" in confirmation.warning
    assert "git restore" in confirmation.details


def test_discard_confirmation_for_staged_new_file_mentions_deletion() -> None:
    added = ChangedFile(path="новый.txt", staged_change=FileChangeType.ADDED)

    confirmation = discard_confirmation(added, has_head=True)

    assert "нет в последнем коммите" in confirmation.warning
    assert "удалён из индекса и рабочей директории" in confirmation.warning


def test_discard_confirmation_without_commits_keeps_file_in_worktree() -> None:
    staged = ChangedFile(path="первый.txt", staged_change=FileChangeType.ADDED)

    confirmation = discard_confirmation(staged, has_head=False)

    assert "нет коммитов" in confirmation.warning
    assert "неотслеживаемый" in confirmation.warning


def test_discard_confirmation_for_untracked_file_and_directory() -> None:
    file = ChangedFile(path="заметки.txt", is_untracked=True)

    file_confirmation = discard_confirmation(file, has_head=True)

    # Для untracked отдельное подтверждение: удаляется сам файл.
    assert file_confirmation.title == "Discard Changes — удаление"
    assert "неотслеживаемый файл" in file_confirmation.question
    assert "необратима" in file_confirmation.warning
    assert "удалён с диска" in file_confirmation.warning

    directory = ChangedFile(path="new dir/", is_untracked=True)

    directory_confirmation = discard_confirmation(directory, has_head=True)

    assert "неотслеживаемый каталог" in directory_confirmation.question
    assert "«new dir»" in directory_confirmation.question
    assert "всё его содержимое" in directory_confirmation.warning


def test_discard_confirmation_for_multiple_files_lists_all_paths() -> None:
    tracked = ChangedFile(
        path="src/файл.py", unstaged_change=FileChangeType.MODIFIED
    )
    untracked = ChangedFile(path="заметки.txt", is_untracked=True)

    confirmation = discard_confirmation((tracked, untracked), has_head=True)

    assert "2 файла" in confirmation.title
    assert "выбранных файлов (2)" in confirmation.question
    assert "необратима" in confirmation.warning
    assert "Отслеживаемые файлы (1)" in confirmation.warning
    assert "Неотслеживаемые файлы и каталоги (1)" in confirmation.warning
    assert "src/файл.py" in confirmation.details
    assert "заметки.txt" in confirmation.details
    assert "удалён с диска" in confirmation.details


def test_discard_confirmation_for_rename_shows_both_paths() -> None:
    renamed = ChangedFile(
        path="новый.txt",
        old_path="старый.txt",
        staged_change=FileChangeType.RENAMED,
    )

    confirmation = discard_confirmation(renamed, has_head=True)

    assert "старый.txt → новый.txt" in confirmation.question
    assert "старый.txt" in confirmation.details
    assert "новый.txt" in confirmation.details


# --- незавершённая Git-операция (FR-GITOPS-01/02) ---


def _operation_state(
    kind: GitOperationKind = GitOperationKind.MERGE,
    *,
    conflicted_paths: tuple[str, ...] = ("conflict.txt",),
    can_continue: bool = False,
    can_abort: bool = True,
    can_skip: bool = False,
) -> GitOperationState:
    return GitOperationState(
        kind=kind,
        conflicted_paths=conflicted_paths,
        can_continue=can_continue,
        can_abort=can_abort,
        can_skip=can_skip,
        reason=None if can_continue else "unmerged-conflicts",
    )


def test_operation_block_is_hidden_without_operation(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(
        (ChangedFile(path="file.txt", unstaged_change=FileChangeType.MODIFIED),)
    )

    assert panel.operation_group.isHidden()
    assert panel.conflicts_group.isHidden()
    assert panel.writes_blocked is False


def test_operation_block_shows_kind_paths_and_actions(qt_app) -> None:
    panel = ChangesPanel()
    conflicts = (
        ChangedFile(
            path="conflict.txt",
            is_conflicted=True,
            conflict_type=ConflictType.BOTH_MODIFIED,
        ),
    )
    panel.set_changes(conflicts)
    panel.set_operation_state(_operation_state())

    assert not panel.operation_group.isHidden()
    assert "Слияние" in panel.operation_title_label.text()
    assert "Конфликтующих файлов: 1" in panel.operation_details_label.text()
    assert panel.operation_state.kind is GitOperationKind.MERGE
    assert not panel.conflicts_group.isHidden()
    assert panel.conflicts_tree.topLevelItem(0).text(0) == "conflict.txt"
    assert "UU" in panel.conflicts_tree.topLevelItem(0).text(1)

    assert panel.continue_operation_button.isEnabled() is False
    assert panel.skip_operation_button.isEnabled() is False
    assert panel.abort_operation_button.isEnabled() is True


def test_operation_block_enables_continue_skip_abort_by_capabilities(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(())
    panel.set_operation_state(
        _operation_state(
            GitOperationKind.CHERRY_PICK,
            conflicted_paths=(),
            can_continue=True,
            can_skip=True,
        )
    )

    assert panel.continue_operation_button.isEnabled() is True
    assert panel.skip_operation_button.isEnabled() is True
    assert panel.abort_operation_button.isEnabled() is True


def test_unsupported_operation_hides_actions_and_blocks_writes(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(
        (
            ChangedFile(path="staged.txt", staged_change=FileChangeType.ADDED),
            ChangedFile(path="modified.txt", unstaged_change=FileChangeType.MODIFIED),
        )
    )
    panel.set_operation_state(
        GitOperationState(
            kind=GitOperationKind.UNSUPPORTED, reason="rebase-in-progress"
        )
    )

    assert "Неподдерживаемая" in panel.operation_title_label.text()
    assert panel.continue_operation_button.isHidden()
    assert panel.skip_operation_button.isHidden()
    assert panel.abort_operation_button.isHidden()
    assert panel.writes_blocked is True
    assert panel.stage_all_button.isEnabled() is False
    assert panel.unstage_all_button.isEnabled() is False
    assert panel.commit_button.isEnabled() is False
    assert panel.discard_button.isEnabled() is False
    assert panel.refresh_button.isEnabled() is True


def test_active_operation_disables_all_write_buttons_but_keeps_read_only(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    panel.set_operation_state(_operation_state())

    panel.unstaged_tree.setCurrentItem(panel.unstaged_tree.topLevelItem(0))
    assert panel.stage_button.isEnabled() is False
    assert panel.stage_all_button.isEnabled() is False
    assert panel.unstage_all_button.isEnabled() is False
    assert panel.commit_button.isEnabled() is False
    assert panel.diff_button.isEnabled() is True

    panel.staged_tree.setCurrentItem(panel.staged_tree.topLevelItem(0))
    assert panel.unstage_button.isEnabled() is False


def test_operation_state_none_restores_write_buttons(qt_app) -> None:
    panel = ChangesPanel()
    panel.set_changes(CHANGES)
    panel.set_operation_state(_operation_state())
    panel.set_operation_state(None)

    assert panel.operation_group.isHidden()
    assert panel.conflicts_group.isHidden()
    assert panel.writes_blocked is False
    assert panel.stage_all_button.isEnabled() is True
    assert panel.commit_button.isEnabled() is True


def test_mark_resolved_context_menu_emits_the_conflict_path(qt_app, monkeypatch) -> None:
    panel = ChangesPanel()
    conflicts = (
        ChangedFile(
            path="conflict.txt",
            is_conflicted=True,
            conflict_type=ConflictType.DELETED_BY_US,
        ),
    )
    panel.set_changes(conflicts)
    panel.set_operation_state(_operation_state())
    requested: list[str] = []
    panel.mark_resolved_requested.connect(requested.append)

    class FakeMenu:
        def __init__(self, _parent) -> None:
            self._action = None

        def addAction(self, _text):  # noqa: N802 - повторяет API QMenu
            self._action = object()
            return self._action

        def exec(self, _position):  # noqa: A003 - повторяет API QMenu
            return self._action

    import git_visualizer.presentation.widgets.changes_panel as changes_module

    monkeypatch.setattr(changes_module, "QMenu", FakeMenu)
    item = panel.conflicts_tree.topLevelItem(0)
    rect = panel.conflicts_tree.visualItemRect(item)
    panel._show_conflicts_menu(rect.center())

    assert requested == ["conflict.txt"]
