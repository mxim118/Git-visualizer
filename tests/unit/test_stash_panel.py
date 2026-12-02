"""GUI-тесты вкладки Stash: список, доступность действий и сообщения."""

from __future__ import annotations

from datetime import datetime, timezone

from git_visualizer.domain.models import StashEntry
from git_visualizer.presentation.stash_texts import (
    format_stash_date,
    stash_availability_hint,
)
from git_visualizer.presentation.widgets.stash_panel import StashPanel

NOW = datetime(2024, 1, 2, 3, 4, tzinfo=timezone.utc)
HASH_A = "a" * 40
HASH_B = "b" * 40

ENTRIES = (
    StashEntry(
        selector="stash@{0}",
        commit_hash=HASH_A,
        message="On main: первая",
        created_at=NOW,
    ),
    StashEntry(
        selector="stash@{1}",
        commit_hash=HASH_B,
        message="On main: вторая",
        created_at=NOW,
    ),
)


def ready_panel(
    *,
    has_head: bool = True,
    has_changes: bool = True,
    has_unmerged: bool = False,
) -> StashPanel:
    panel = StashPanel()
    panel.set_context(
        has_head=has_head,
        has_changes=has_changes,
        has_unmerged=has_unmerged,
    )
    panel.set_entries(ENTRIES)
    return panel


def test_empty_state_is_explicit(qt_app) -> None:
    panel = StashPanel()
    panel.set_context(has_head=True, has_changes=False, has_unmerged=False)
    panel.set_entries(())

    assert panel.entries == ()
    assert panel.selected_entry is None
    assert panel.tree.topLevelItemCount() == 1
    assert panel.tree.topLevelItem(0).text(0) == "Сохранённых изменений нет"
    assert panel.is_loaded is True
    assert panel.show_button.isEnabled() is False
    assert panel.apply_button.isEnabled() is False
    assert panel.pop_button.isEnabled() is False
    assert panel.drop_button.isEnabled() is False


def test_list_shows_selector_message_date_and_short_hash(qt_app) -> None:
    panel = ready_panel()

    assert panel.tree.topLevelItemCount() == 2
    first = panel.tree.topLevelItem(0)
    assert first.text(0) == "stash@{0}"
    assert first.text(1) == "On main: первая"
    assert first.text(2) == format_stash_date(NOW)
    assert first.text(3) == HASH_A[:7]


def test_create_requires_message_and_available_state(qt_app) -> None:
    panel = ready_panel()
    assert panel.create_button.isEnabled() is False
    assert "сообщение" in panel.create_button.toolTip().lower()

    panel.message_edit.setText("  моя работа  ")
    assert panel.create_button.isEnabled() is True

    requested: list[str] = []
    panel.create_requested.connect(requested.append)
    panel.create_button.click()
    assert requested == ["моя работа"]

    # Однострочность и непустоту окончательно проверяет Application; панель
    # отправляет только непустое после trim сообщение.
    panel.message_edit.clear()
    assert panel.create_button.isEnabled() is False


def test_create_is_disabled_for_unborn_with_visible_reason(qt_app) -> None:
    panel = ready_panel(has_head=False, has_changes=True)
    panel.message_edit.setText("work")

    assert panel.create_button.isEnabled() is False
    assert "первый коммит" in panel.hint_label.text()
    assert "первый коммит" in panel.create_button.toolTip()


def test_create_is_disabled_without_changes(qt_app) -> None:
    panel = ready_panel(has_head=True, has_changes=False)
    panel.message_edit.setText("work")

    assert panel.create_button.isEnabled() is False
    assert panel.hint_label.text() == "Нет изменений для сохранения."


def test_create_is_disabled_with_unmerged_files(qt_app) -> None:
    panel = ready_panel(has_head=True, has_changes=True, has_unmerged=True)
    panel.message_edit.setText("work")

    assert panel.create_button.isEnabled() is False
    assert "конфликтующие файлы" in panel.hint_label.text()


def test_selection_enables_show_and_drop(qt_app) -> None:
    panel = ready_panel()
    assert panel.show_button.isEnabled() is False
    assert panel.drop_button.isEnabled() is False

    panel.tree.setCurrentItem(panel.tree.topLevelItem(1))

    assert panel.selected_entry == ENTRIES[1]
    assert panel.show_button.isEnabled() is True
    assert panel.drop_button.isEnabled() is True


def test_apply_and_pop_require_clean_worktree(qt_app) -> None:
    panel = ready_panel(has_changes=True)
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))

    assert panel.apply_button.isEnabled() is False
    assert panel.pop_button.isEnabled() is False
    assert "сохраните или уберите" in panel.apply_button.toolTip()
    assert "сохраните или уберите" in panel.pop_button.toolTip()

    panel.set_context(has_head=True, has_changes=False, has_unmerged=False)

    assert panel.apply_button.isEnabled() is True
    assert panel.pop_button.isEnabled() is True
    # Drop от чистоты дерева не зависит.
    assert panel.drop_button.isEnabled() is True


def test_apply_and_pop_require_selection(qt_app) -> None:
    panel = ready_panel(has_changes=False)

    assert panel.is_loaded is True
    assert panel.apply_button.isEnabled() is False
    assert "Выберите запись" in panel.apply_button.toolTip()


def test_actions_emit_selected_entry(qt_app) -> None:
    panel = ready_panel(has_changes=False)
    shown: list[StashEntry] = []
    applied: list[StashEntry] = []
    popped: list[StashEntry] = []
    dropped: list[StashEntry] = []
    selections: list[None] = []
    panel.show_requested.connect(shown.append)
    panel.apply_requested.connect(applied.append)
    panel.pop_requested.connect(popped.append)
    panel.drop_requested.connect(dropped.append)
    panel.selection_changed.connect(lambda: selections.append(None))
    panel.tree.setCurrentItem(panel.tree.topLevelItem(1))

    panel.show_button.click()
    panel.apply_button.click()
    panel.pop_button.click()
    panel.drop_button.click()

    assert shown == [ENTRIES[1]]
    assert applied == [ENTRIES[1]]
    assert popped == [ENTRIES[1]]
    assert dropped == [ENTRIES[1]]
    assert selections


def test_selection_is_preserved_by_commit_hash_when_selectors_shift(qt_app) -> None:
    panel = ready_panel(has_changes=False)
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))
    selected = panel.selected_entry
    assert selected is not None and selected.commit_hash == HASH_A

    # Новая запись сдвинула selector: та же запись теперь stash@{1}.
    shifted = (
        StashEntry(
            selector="stash@{0}",
            commit_hash=HASH_B,
            message=ENTRIES[1].message,
            created_at=NOW,
        ),
        StashEntry(
            selector="stash@{1}",
            commit_hash=HASH_A,
            message=ENTRIES[0].message,
            created_at=NOW,
        ),
    )
    panel.set_entries(shifted)

    assert panel.selected_entry is not None
    assert panel.selected_entry.commit_hash == HASH_A
    assert panel.selected_entry.selector == "stash@{1}"
    assert panel.tree.currentItem() is panel.tree.topLevelItem(1)


def test_selection_is_cleared_when_entry_disappears(qt_app) -> None:
    panel = ready_panel(has_changes=False)
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))

    panel.set_entries((ENTRIES[1],))

    assert panel.selected_entry is None
    assert panel.apply_button.isEnabled() is False


def test_selection_survives_reload_and_selector_shift(qt_app) -> None:
    panel = ready_panel(has_changes=False)
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))

    # Перечитывание списка после операции снова делает запись stash@{1}.
    panel.set_loading()
    assert panel.selected_entry is None
    shifted = (
        StashEntry(
            selector="stash@{0}",
            commit_hash=HASH_B,
            message=ENTRIES[1].message,
            created_at=NOW,
        ),
        StashEntry(
            selector="stash@{1}",
            commit_hash=HASH_A,
            message=ENTRIES[0].message,
            created_at=NOW,
        ),
    )
    panel.set_entries(shifted)

    assert panel.selected_entry is not None
    assert panel.selected_entry.commit_hash == HASH_A
    assert panel.selected_entry.selector == "stash@{1}"
    assert panel.apply_button.isEnabled() is True


def test_busy_state_blocks_actions_and_shows_text(qt_app) -> None:
    panel = ready_panel(has_changes=False)
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))

    panel.set_busy(True)

    assert panel.status_label.text() == "Выполняется Stash…"
    assert panel.create_button.isEnabled() is False
    assert panel.show_button.isEnabled() is False
    assert panel.apply_button.isEnabled() is False
    assert panel.refresh_button.isEnabled() is False
    assert panel.message_edit.isEnabled() is False

    panel.set_busy(False)
    assert panel.status_label.text() == ""
    assert panel.show_button.isEnabled() is True


def test_loading_and_error_states_are_explicit(qt_app) -> None:
    panel = ready_panel()

    panel.set_loading()

    assert panel.is_loading is True
    assert panel.is_loaded is False
    assert panel.entries == ()
    assert panel.tree.topLevelItem(0).text(0) == "Загрузка Stash…"
    assert panel.status_label.text() == "Загрузка Stash…"
    assert panel.create_button.isEnabled() is False
    assert panel.refresh_button.isEnabled() is False

    panel.set_error("Не удалось загрузить список Stash.")

    assert panel.is_loading is False
    assert panel.tree.topLevelItem(0).text(0) == "Не удалось загрузить"
    assert panel.status_label.text() == "Не удалось загрузить список Stash."


def test_clear_resets_message_selection_and_context(qt_app) -> None:
    panel = ready_panel(has_changes=False)
    panel.tree.setCurrentItem(panel.tree.topLevelItem(0))
    panel.message_edit.setText("текст")

    panel.clear()

    assert panel.entries == ()
    assert panel.selected_entry is None
    assert panel.message_edit.text() == ""
    assert panel.hint_label.isHidden()
    assert panel.create_button.isEnabled() is False
    assert "первый коммит" not in panel.hint_label.text()


def test_availability_hint_order() -> None:
    assert "первый коммит" in stash_availability_hint(
        has_head=False, has_changes=True, has_unmerged=True
    )
    assert "конфликтующие" in stash_availability_hint(
        has_head=True, has_changes=True, has_unmerged=True
    )
    assert stash_availability_hint(
        has_head=True, has_changes=False, has_unmerged=False
    ) == "Нет изменений для сохранения."
    assert stash_availability_hint(
        has_head=True, has_changes=True, has_unmerged=False
    ) == ""
