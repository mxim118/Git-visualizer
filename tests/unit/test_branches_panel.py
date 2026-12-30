"""Тесты левой панели веток: отображение, выбор и запросы действий."""

from __future__ import annotations

from datetime import datetime, timezone

import pytest
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog

from git_visualizer.domain.models import Branch, Commit, Remote, Tag
from git_visualizer.presentation.widgets.branches_panel import BranchesPanel

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
HASH = "a" * 40


def make_commit(*, label: str = "a") -> Commit:
    commit_hash = label.ljust(40, "a")
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=(),
        author_name="Test",
        author_email="test@example.com",
        authored_at=NOW,
        committer_name="Test",
        committer_email="test@example.com",
        committed_at=NOW,
        subject="Selected commit",
        body="",
    )


def make_branches() -> tuple[Branch, ...]:
    return (
        Branch(name="main", is_remote=False, is_current=True, commit_hash=HASH),
        Branch(name="dev", is_remote=False, is_current=False, commit_hash=HASH),
        Branch(name="origin/main", is_remote=True, is_current=False, commit_hash=HASH),
    )


def make_panel() -> BranchesPanel:
    panel = BranchesPanel()
    panel.set_branches(
        make_branches(),
        (Remote(name="origin", fetch_url="https://example.com/repo.git"),),
    )
    return panel


def find_branch_item(panel: BranchesPanel, name: str):
    for index in range(panel.tree.topLevelItemCount()):
        group = panel.tree.topLevelItem(index)
        for child_index in range(group.childCount()):
            child = group.child(child_index)
            branch = child.data(0, Qt.ItemDataRole.UserRole)
            if isinstance(branch, Branch) and branch.name == name:
                return child
    return None


def install_dialog(
    panel: BranchesPanel,
    *,
    name: str = "feature/new",
    start_point_hash: object = None,
    result: QDialog.DialogCode = QDialog.DialogCode.Accepted,
) -> list[Commit | None]:
    """Подменяет модальное окно и возвращает список переданных ему коммитов."""
    commits: list[Commit | None] = []

    class FakeDialog:
        branch_name = name
        start_point = start_point_hash

        def exec(self) -> QDialog.DialogCode:
            return result

    def make_dialog() -> FakeDialog:
        commits.append(panel._selected_commit)
        return FakeDialog()

    panel._create_branch_dialog = make_dialog  # type: ignore[method-assign]
    return commits


def test_panel_shows_local_and_remote_branches_and_highlights_current(qt_app) -> None:
    panel = make_panel()
    try:
        local_group = panel.tree.topLevelItem(0)
        remote_group = panel.tree.topLevelItem(1)
        assert local_group.text(0) == "Локальные ветки"
        assert [local_group.child(i).text(0) for i in range(local_group.childCount())] == [
            "main  (текущая)",
            "dev",
        ]
        assert [remote_group.child(i).text(0) for i in range(remote_group.childCount())] == [
            "origin/main"
        ]
        current = local_group.child(0)
        assert current.font(0).bold()
        assert "HEAD" not in current.text(0)  # текущая выделена суффиксом и жирным
        assert panel.tree.topLevelItem(2).text(0) == "Теги"
        assert panel.tree.topLevelItem(3).text(0) == "Remote"
        assert panel.create_button.text() == "Создать ветку"
        assert not panel.switch_branch_action.isEnabled()
    finally:
        panel.close()


def test_selecting_local_branch_enables_switch_and_emits_request(qt_app) -> None:
    panel = make_panel()
    requested: list[str] = []
    panel.switch_branch_requested.connect(requested.append)
    try:
        assert panel.select_branch("dev")
        assert panel.switch_branch_action.isEnabled()
        assert (
            "main" in panel.switch_branch_action.toolTip()
            or "dev" in panel.switch_branch_action.toolTip()
        )

        panel.switch_branch_action.trigger()

        assert requested == ["dev"]
    finally:
        panel.close()


def test_remote_and_current_branches_cannot_be_switched(qt_app) -> None:
    panel = make_panel()
    requested: list[str] = []
    panel.switch_branch_requested.connect(requested.append)
    try:
        assert panel.select_branch("origin/main", remote=True)
        assert not panel.switch_branch_action.isEnabled()
        assert "tracking branch" in panel.switch_branch_action.toolTip()
        panel.switch_branch_action.trigger()
        assert requested == []

        assert panel.select_branch("main")
        assert not panel.switch_branch_action.isEnabled()
        assert panel.switch_branch_action.toolTip() == "Это текущая ветка."
        panel.switch_branch_action.trigger()
        assert requested == []
    finally:
        panel.close()


def test_double_click_local_branch_emits_switch(qt_app) -> None:
    panel = make_panel()
    requested: list[str] = []
    panel.switch_branch_requested.connect(requested.append)
    try:
        item = find_branch_item(panel, "dev")
        assert item is not None
        panel.tree.itemDoubleClicked.emit(item, 0)

        assert requested == ["dev"]
    finally:
        panel.close()


def test_create_button_opens_dialog_and_emits_accepted_values(qt_app) -> None:
    panel = make_panel()
    requested: list[tuple[str, object]] = []
    panel.create_branch_requested.connect(
        lambda name, start_point: requested.append((name, start_point))
    )
    commits = install_dialog(panel)
    try:
        assert panel.create_button.isEnabled()
        assert "окно создания" in panel.create_button.toolTip()

        panel.create_button.click()

        assert commits == [None]
        assert requested == [("feature/new", None)]
    finally:
        panel.close()


def test_create_dialog_gets_selected_commit_and_its_start_point(qt_app) -> None:
    panel = make_panel()
    commit = make_commit()
    requested: list[tuple[str, object]] = []
    panel.create_branch_requested.connect(
        lambda name, start_point: requested.append((name, start_point))
    )
    commits = install_dialog(
        panel, name="from-selected", start_point_hash=commit.hash
    )
    try:
        panel.set_selected_commit(commit)
        assert panel.create_button.isEnabled()
        assert commit.short_hash in panel.create_button.toolTip()

        panel.create_button.click()

        assert commits == [commit]
        assert requested == [("from-selected", commit.hash)]
    finally:
        panel.close()


def test_cancelled_create_dialog_emits_nothing(qt_app) -> None:
    panel = make_panel()
    requested: list[tuple[str, object]] = []
    panel.create_branch_requested.connect(
        lambda name, start_point: requested.append((name, start_point))
    )
    install_dialog(panel, result=QDialog.DialogCode.Rejected)
    try:
        panel.create_button.click()

        assert requested == []
    finally:
        panel.close()


def test_disabled_create_button_does_not_open_dialog(qt_app) -> None:
    panel = make_panel()
    install_dialog(panel)
    opened: list[bool] = []
    original = panel._create_branch_dialog

    def track() -> object:
        opened.append(True)
        return original()

    panel._create_branch_dialog = track  # type: ignore[method-assign]
    try:
        panel.set_busy(True)
        assert not panel.create_button.isEnabled()
        panel.create_button.click()

        assert opened == []
    finally:
        panel.close()


def test_delete_and_rename_actions_are_disabled_without_selection(qt_app) -> None:
    panel = make_panel()
    try:
        assert not panel.delete_branch_action.isEnabled()
        assert not panel.rename_branch_action.isEnabled()
        assert panel.delete_branch_action.text() == "Удалить"
        assert panel.rename_branch_action.text() == "Переименовать"
        assert "Выберите локальную или remote-tracking" in (
            panel.delete_branch_action.toolTip()
        )
        assert "Выберите локальную ветку" in panel.rename_branch_action.toolTip()
    finally:
        panel.close()


def test_busy_panel_blocks_actions_but_keeps_the_list(qt_app) -> None:
    panel = make_panel()
    try:
        assert panel.select_branch("dev")
        panel.set_busy(True)

        assert not panel.create_button.isEnabled()
        assert not panel.switch_branch_action.isEnabled()
        assert not panel.rename_branch_action.isEnabled()
        assert not panel.delete_branch_action.isEnabled()
        assert panel.tree.topLevelItem(0).childCount() == 2

        panel.set_busy(False)

        assert panel.switch_branch_action.isEnabled()
        assert panel.create_button.isEnabled()
        assert panel.rename_branch_action.isEnabled()
        assert panel.delete_branch_action.isEnabled()
    finally:
        panel.close()


def test_clear_resets_list_and_actions(qt_app) -> None:
    panel = make_panel()
    try:
        panel.set_selected_commit(make_commit())
        panel.clear()

        assert panel.tree.topLevelItemCount() == 0
        assert panel.selected_branch is None
        assert not panel.create_button.isEnabled()
        assert not panel.switch_branch_action.isEnabled()
        assert not panel.upstream_action.isEnabled()
        assert not panel.delete_branch_action.isEnabled()
        assert not panel.rename_branch_action.isEnabled()
    finally:
        panel.close()


# --- переименование и удаление веток (FR-BRANCH-12–14) ---


def test_rename_is_available_for_current_and_non_current_local_branch(qt_app) -> None:
    panel = make_panel()
    try:
        assert panel.select_branch("main")
        assert panel.rename_branch_action.isEnabled()
        assert "main" in panel.rename_branch_action.toolTip()

        assert panel.select_branch("dev")
        assert panel.rename_branch_action.isEnabled()
        assert "dev" in panel.rename_branch_action.toolTip()

        assert panel.select_branch("origin/main", remote=True)
        assert not panel.rename_branch_action.isEnabled()
        assert "только локальные" in panel.rename_branch_action.toolTip()
    finally:
        panel.close()


def test_delete_is_disabled_for_current_branch_with_reason(qt_app) -> None:
    panel = make_panel()
    try:
        assert panel.select_branch("main")
        assert not panel.delete_branch_action.isEnabled()
        assert (
            "Текущую ветку удалить нельзя"
            in panel.delete_branch_action.toolTip()
        )

        assert panel.select_branch("dev")
        assert panel.delete_branch_action.isEnabled()
        assert "слита" in panel.delete_branch_action.toolTip()
        assert "-D" in panel.delete_branch_action.toolTip()
    finally:
        panel.close()


def test_delete_remote_branch_is_available_only_for_configured_remote(qt_app) -> None:
    panel = make_panel()
    try:
        assert panel.select_branch("origin/main", remote=True)
        assert panel.delete_branch_action.isEnabled()
        assert "origin" in panel.delete_branch_action.toolTip()
        assert "main" in panel.delete_branch_action.toolTip()
    finally:
        panel.close()

    without_remote = BranchesPanel()
    without_remote.set_branches(
        (
            Branch(
                name="origin/main",
                is_remote=True,
                is_current=False,
                commit_hash=HASH,
            ),
        ),
        (),
    )
    try:
        assert without_remote.select_branch("origin/main", remote=True)
        assert not without_remote.delete_branch_action.isEnabled()
        assert "Remote этой ветки не настроен" in (
            without_remote.delete_branch_action.toolTip()
        )
    finally:
        without_remote.close()


def test_remote_branch_target_uses_longest_remote_prefix(qt_app) -> None:
    panel = BranchesPanel()
    branch = Branch(
        name="a/b/feature/x",
        is_remote=True,
        is_current=False,
        commit_hash=HASH,
    )
    panel.set_branches(
        (branch,),
        (
            Remote(name="a", fetch_url="https://example.com/a.git"),
            Remote(name="a/b", fetch_url="https://example.com/ab.git"),
        ),
    )
    try:
        assert panel.remote_branch_target(branch) == ("a/b", "feature/x")
    finally:
        panel.close()


def install_rename_dialog(
    panel: BranchesPanel,
    *,
    new_name: str = "feature/renamed",
    result: QDialog.DialogCode = QDialog.DialogCode.Accepted,
) -> list[Branch]:
    opened: list[Branch] = []

    class FakeDialog:
        branch_name = new_name

        def exec(self) -> QDialog.DialogCode:
            return result

    def make_dialog(branch: Branch) -> FakeDialog:
        opened.append(branch)
        return FakeDialog()

    panel._create_rename_dialog = make_dialog  # type: ignore[method-assign]
    return opened


def test_rename_action_opens_dialog_and_emits_old_and_new_names(qt_app) -> None:
    panel = make_panel()
    requested: list[tuple[str, str]] = []
    panel.rename_branch_requested.connect(
        lambda old, new: requested.append((old, new))
    )
    opened = install_rename_dialog(panel)
    try:
        assert panel.select_branch("dev")
        panel.rename_branch_action.trigger()

        assert [branch.name for branch in opened] == ["dev"]
        assert requested == [("dev", "feature/renamed")]
    finally:
        panel.close()


def test_cancelled_rename_dialog_emits_nothing(qt_app) -> None:
    panel = make_panel()
    requested: list[tuple[str, str]] = []
    panel.rename_branch_requested.connect(
        lambda old, new: requested.append((old, new))
    )
    install_rename_dialog(panel, result=QDialog.DialogCode.Rejected)
    try:
        assert panel.select_branch("dev")
        panel.rename_branch_action.trigger()

        assert requested == []
    finally:
        panel.close()


def test_delete_action_emits_local_branch_name(qt_app) -> None:
    panel = make_panel()
    requested: list[str] = []
    panel.delete_branch_requested.connect(requested.append)
    try:
        assert panel.select_branch("dev")
        panel.delete_branch_action.trigger()

        assert requested == ["dev"]
    finally:
        panel.close()


def test_delete_action_emits_remote_and_short_branch_name(qt_app) -> None:
    panel = make_panel()
    requested: list[tuple[str, str]] = []
    panel.delete_remote_branch_requested.connect(
        lambda remote, branch: requested.append((remote, branch))
    )
    try:
        assert panel.select_branch("origin/main", remote=True)
        panel.delete_branch_action.trigger()

        assert requested == [("origin", "main")]
    finally:
        panel.close()


def test_current_branch_delete_trigger_emits_nothing(qt_app) -> None:
    panel = make_panel()
    requested: list[str] = []
    panel.delete_branch_requested.connect(requested.append)
    try:
        assert panel.select_branch("main")
        assert not panel.delete_branch_action.isEnabled()
        panel.delete_branch_action.trigger()

        assert requested == []
    finally:
        panel.close()


# --- upstream в подсказке ветки (Ahead/Behind — только в TopBar) ---


def upstream_panel(
    *,
    branches: tuple[Branch, ...] | None = None,
) -> BranchesPanel:
    panel = BranchesPanel()
    panel.set_branches(
        branches
        if branches is not None
        else (
            Branch(
                name="main",
                is_remote=False,
                is_current=True,
                commit_hash=HASH,
                upstream="origin/main",
            ),
            Branch(
                name="dev",
                is_remote=False,
                is_current=False,
                commit_hash=HASH,
                upstream="origin/main",
            ),
            Branch(
                name="plain",
                is_remote=False,
                is_current=False,
                commit_hash=HASH,
            ),
            Branch(
                name="origin/main",
                is_remote=True,
                is_current=False,
                commit_hash=HASH,
            ),
        ),
        (Remote(name="origin", fetch_url="https://example.com/repo.git"),),
    )
    return panel


def test_branch_item_has_no_ahead_behind_counts(qt_app) -> None:
    panel = upstream_panel()
    try:
        main_item = find_branch_item(panel, "main")
        dev_item = find_branch_item(panel, "dev")
        assert main_item is not None and dev_item is not None
        assert main_item.text(0) == "main  (текущая)"
        assert dev_item.text(0) == "dev"
        # Ahead/Behind в списке не отображаются вовсе — только в TopBar.
        for item in (main_item, dev_item):
            assert "Ahead" not in item.text(0)
            assert "Behind" not in item.text(0)
            assert "Ahead" not in item.toolTip(0)
            assert "Behind" not in item.toolTip(0)
    finally:
        panel.close()


def test_branch_tooltip_keeps_only_the_upstream_name(qt_app) -> None:
    panel = upstream_panel()
    try:
        main_item = find_branch_item(panel, "main")
        plain_item = find_branch_item(panel, "plain")
        assert main_item is not None and plain_item is not None

        assert "Отслеживает: origin/main" in main_item.toolTip(0)
        assert "Upstream не настроен" not in main_item.toolTip(0)
        assert "Upstream" not in plain_item.toolTip(0)
    finally:
        panel.close()


def test_upstream_action_is_available_for_current_non_current_and_detached(
    qt_app,
) -> None:
    panel = upstream_panel()
    try:
        assert panel.select_branch("main")
        assert panel.upstream_action.isEnabled()
        assert "main" in panel.upstream_action.toolTip()

        assert panel.select_branch("dev")
        assert panel.upstream_action.isEnabled()

        assert panel.select_branch("origin/main", remote=True)
        assert panel.upstream_action.isEnabled() is False
        assert "только у локальных" in panel.upstream_action.toolTip()

        # Detached HEAD: ни одна ветка не текущая, но upstream выбранной доступен.
        panel.set_branches(
            (
                Branch(
                    name="main",
                    is_remote=False,
                    is_current=False,
                    commit_hash=HASH,
                ),
                Branch(
                    name="origin/main",
                    is_remote=True,
                    is_current=False,
                    commit_hash=HASH,
                ),
            ),
            (),
        )
        assert panel.select_branch("main")
        assert panel.upstream_action.isEnabled()
    finally:
        panel.close()


def test_upstream_action_is_disabled_while_busy(qt_app) -> None:
    panel = upstream_panel()
    try:
        assert panel.select_branch("dev")
        panel.set_busy(True)

        assert panel.upstream_action.isEnabled() is False
        panel.set_busy(False)
        assert panel.upstream_action.isEnabled()
    finally:
        panel.close()


def install_upstream_dialog(
    panel: BranchesPanel,
    *,
    upstream: str | None = "origin/main",
    unset: bool = False,
    result: QDialog.DialogCode = QDialog.DialogCode.Accepted,
) -> list[Branch]:
    """Подменяет модальное окно upstream и возвращает переданные ему ветки."""
    branches: list[Branch] = []

    class FakeDialog:
        unset_requested = unset
        selected_upstream = upstream

        def exec(self) -> QDialog.DialogCode:
            return result

    def make_dialog(branch: Branch) -> FakeDialog:
        branches.append(branch)
        return FakeDialog()

    panel._create_upstream_dialog = make_dialog  # type: ignore[method-assign]
    return branches


def test_upstream_action_emits_set_request_for_selected_non_current_branch(
    qt_app,
) -> None:
    panel = upstream_panel()
    requested: list[tuple[str, str]] = []
    panel.set_upstream_requested.connect(
        lambda branch, upstream: requested.append((branch, upstream))
    )
    branches = install_upstream_dialog(panel)
    try:
        assert panel.select_branch("dev")
        panel.upstream_action.trigger()

        assert [branch.name for branch in branches] == ["dev"]
        assert requested == [("dev", "origin/main")]
    finally:
        panel.close()


def test_upstream_action_emits_set_request_for_current_branch(qt_app) -> None:
    panel = upstream_panel()
    requested: list[tuple[str, str]] = []
    panel.set_upstream_requested.connect(
        lambda branch, upstream: requested.append((branch, upstream))
    )
    install_upstream_dialog(panel)
    try:
        assert panel.select_branch("main")
        panel.upstream_action.trigger()

        assert requested == [("main", "origin/main")]
    finally:
        panel.close()


def test_upstream_dialog_can_emit_unset_request(qt_app) -> None:
    panel = upstream_panel()
    requested: list[str] = []
    panel.unset_upstream_requested.connect(requested.append)
    install_upstream_dialog(panel, upstream=None, unset=True)
    try:
        assert panel.select_branch("dev")
        panel.upstream_action.trigger()

        assert requested == ["dev"]
    finally:
        panel.close()


def test_cancelled_upstream_dialog_emits_nothing(qt_app) -> None:
    panel = upstream_panel()
    set_requests: list[tuple[str, str]] = []
    unset_requests: list[str] = []
    panel.set_upstream_requested.connect(
        lambda branch, upstream: set_requests.append((branch, upstream))
    )
    panel.unset_upstream_requested.connect(unset_requests.append)
    install_upstream_dialog(panel, result=QDialog.DialogCode.Rejected)
    try:
        assert panel.select_branch("dev")
        panel.upstream_action.trigger()

        assert set_requests == []
        assert unset_requests == []
    finally:
        panel.close()


# --- tracking branch из remote-tracking ветки (FR-BRANCH-08) ---


def install_tracking_dialog(
    panel: BranchesPanel,
    *,
    local_name: str = "feature/local",
    result: QDialog.DialogCode = QDialog.DialogCode.Accepted,
) -> list[tuple[Branch, str]]:
    """Подменяет окно tracking branch; возвращает ветку и предложенное имя."""
    opened: list[tuple[Branch, str]] = []

    class FakeDialog:
        branch_name = local_name

        def exec(self) -> QDialog.DialogCode:
            return result

    def make_dialog(branch: Branch) -> FakeDialog:
        opened.append((branch, panel.suggested_local_name(branch)))
        return FakeDialog()

    panel._create_tracking_dialog = make_dialog  # type: ignore[method-assign]
    return opened


def test_track_action_is_available_only_for_remote_branches(qt_app) -> None:
    panel = make_panel()
    try:
        assert not panel.track_branch_action.isEnabled()
        assert "Выберите remote-tracking" in panel.track_branch_action.toolTip()

        assert panel.select_branch("main")
        assert not panel.track_branch_action.isEnabled()
        assert "только из remote-tracking" in panel.track_branch_action.toolTip()

        assert panel.select_branch("origin/main", remote=True)
        assert panel.track_branch_action.isEnabled()
        assert "origin/main" in panel.track_branch_action.toolTip()
        assert "Сеть не используется" in panel.track_branch_action.toolTip()
    finally:
        panel.close()


def test_track_action_is_disabled_for_remote_branch_without_commits(qt_app) -> None:
    panel = BranchesPanel()
    panel.set_branches(
        (
            Branch(
                name="origin/empty",
                is_remote=True,
                is_current=False,
                commit_hash=None,
            ),
        ),
        (),
    )
    try:
        assert panel.select_branch("origin/empty", remote=True)
        assert not panel.track_branch_action.isEnabled()
        assert "нет коммитов" in panel.track_branch_action.toolTip()
    finally:
        panel.close()


def test_track_action_is_disabled_while_busy(qt_app) -> None:
    panel = make_panel()
    try:
        assert panel.select_branch("origin/main", remote=True)
        panel.set_busy(True)

        assert not panel.track_branch_action.isEnabled()
        assert "Выполняется" in panel.track_branch_action.toolTip()
    finally:
        panel.close()


def test_track_action_opens_dialog_with_suggested_short_name_and_emits(
    qt_app,
) -> None:
    panel = make_panel()
    requested: list[tuple[str, str]] = []
    panel.track_branch_requested.connect(
        lambda remote, local: requested.append((remote, local))
    )
    opened = install_tracking_dialog(panel, local_name="local/feature")
    try:
        assert panel.select_branch("origin/main", remote=True)
        panel.track_branch_action.trigger()

        assert [(branch.name, name) for branch, name in opened] == [
            ("origin/main", "main")
        ]
        assert requested == [("origin/main", "local/feature")]
    finally:
        panel.close()


def test_cancelled_tracking_dialog_emits_nothing(qt_app) -> None:
    panel = make_panel()
    requested: list[tuple[str, str]] = []
    panel.track_branch_requested.connect(
        lambda remote, local: requested.append((remote, local))
    )
    install_tracking_dialog(panel, result=QDialog.DialogCode.Rejected)
    try:
        assert panel.select_branch("origin/main", remote=True)
        panel.track_branch_action.trigger()

        assert requested == []
    finally:
        panel.close()


def test_suggested_local_name_uses_longest_matching_remote(qt_app) -> None:
    panel = BranchesPanel()
    branch = Branch(
        name="a/b/feature/x",
        is_remote=True,
        is_current=False,
        commit_hash=HASH,
    )
    panel.set_branches(
        (branch,),
        (
            Remote(name="a", fetch_url="https://example.com/a.git"),
            Remote(name="a/b", fetch_url="https://example.com/ab.git"),
        ),
    )
    try:
        # Git допускает «/» в имени remote: префикс выбирается по самому длинному.
        assert panel.suggested_local_name(branch) == "feature/x"

        panel.set_branches((branch,), ())
        assert panel.suggested_local_name(branch) == "b/feature/x"
    finally:
        panel.close()


def test_remote_branch_item_points_to_context_menu_action(qt_app) -> None:
    panel = make_panel()
    try:
        item = find_branch_item(panel, "origin/main")
        assert item is not None
        assert "контекстном меню" in item.toolTip(0)
        assert "только для просмотра" not in item.toolTip(0)

        assert panel.select_branch("origin/main", remote=True)
        menu = panel._create_remote_branch_context_menu()
        try:
            actions = [action for action in menu.actions() if not action.isSeparator()]
            assert actions[0].text() == "Показать на графе"
            assert actions[1:] == [
                panel.track_branch_action,
                panel.compare_branches_action,
                panel.delete_branch_action,
            ]
        finally:
            menu.deleteLater()
    finally:
        panel.close()


def test_local_branch_context_menu_offers_branch_actions(qt_app) -> None:
    panel = make_panel()
    try:
        assert panel.select_branch("dev")
        menu = panel._create_local_branch_context_menu()
        try:
            actions = [action for action in menu.actions() if not action.isSeparator()]
            assert actions[0].text() == "Показать на графе"
            assert actions[1:] == [
                panel.switch_branch_action,
                panel.compare_branches_action,
                panel.merge_branch_action,
                panel.rebase_action,
                panel.upstream_action,
                panel.rename_branch_action,
                panel.delete_branch_action,
            ]
        finally:
            menu.deleteLater()
    finally:
        panel.close()


def test_merge_action_emits_local_full_ref_only(qt_app) -> None:
    panel = make_panel()
    requested = []
    panel.merge_branch_requested.connect(requested.append)
    try:
        assert panel.select_branch("dev")
        panel.merge_branch_action.trigger()
        assert panel.select_branch("main")
        menu = panel._create_local_branch_context_menu()
        assert panel.merge_branch_action not in menu.actions()
        menu.deleteLater()
        panel.merge_branch_action.trigger()
        assert panel.select_branch("origin/main", remote=True)
        panel.merge_branch_action.trigger()
        assert requested == ["refs/heads/dev"]
    finally:
        panel.close()


@pytest.mark.parametrize("branches", [
    (Branch(name="dev", is_remote=False, is_current=False, commit_hash=HASH),),
    (
        Branch(name="main", is_remote=False, is_current=True, commit_hash=None),
        Branch(name="dev", is_remote=False, is_current=False, commit_hash=HASH),
    ),
    (
        Branch(name="main", is_remote=False, is_current=True, commit_hash=HASH),
        Branch(name="dev", is_remote=False, is_current=False, commit_hash=None),
    ),
])
def test_merge_requires_a_source_and_target_tip(qt_app, branches) -> None:
    panel = BranchesPanel()
    try:
        panel.set_branches(branches, ())
        assert panel.select_branch("dev")
        assert not panel.merge_branch_action.isEnabled()
    finally:
        panel.close()


def test_context_menu_is_configured_on_the_tree(qt_app) -> None:
    panel = make_panel()
    try:
        assert (
            panel.tree.contextMenuPolicy()
            == Qt.ContextMenuPolicy.CustomContextMenu
        )
    finally:
        panel.close()


# --- секция тегов ---


def make_tags() -> tuple[Tag, ...]:
    return (
        Tag(
            name="v1",
            object_hash=HASH,
            target_commit_hash=HASH,
            is_annotated=False,
            subject="commit 0",
        ),
        Tag(
            name="v2",
            object_hash="b" * 40,
            target_commit_hash=HASH,
            is_annotated=True,
            subject="Release two",
        ),
    )


def make_tag_panel(*, with_remote: bool = True) -> BranchesPanel:
    panel = BranchesPanel()
    panel.set_branches(
        make_branches(),
        (
            (Remote(name="origin", fetch_url="https://example.com/repo.git"),)
            if with_remote
            else ()
        ),
        make_tags(),
    )
    return panel


def find_tag_item(panel: BranchesPanel, name: str):
    for item in panel._tag_items():
        tag = item.data(0, Qt.ItemDataRole.UserRole)
        if isinstance(tag, Tag) and tag.name == name:
            return item
    return None


def test_tags_are_shown_in_existing_panel_with_type(qt_app) -> None:
    panel = make_tag_panel()
    try:
        group = panel.tree.topLevelItem(2)
        assert group.text(0) == "Теги"
        assert [group.child(i).text(0) for i in range(group.childCount())] == [
            "v1",
            "v2  (annotated)",
        ]
        v1 = find_tag_item(panel, "v1")
        assert v1 is not None
        assert "refs/tags/v1" in v1.toolTip(0)
        assert "Lightweight" in v1.toolTip(0)
        v2 = find_tag_item(panel, "v2")
        assert v2 is not None
        assert "Annotated" in v2.toolTip(0)
        assert "Release two" in v2.toolTip(0)
    finally:
        panel.close()


def test_empty_tags_section_has_explicit_empty_state(qt_app) -> None:
    panel = BranchesPanel()
    panel.set_branches(make_branches(), ())
    try:
        group = panel.tree.topLevelItem(2)
        assert group.text(0) == "Теги"
        assert group.child(0).text(0) == "Тегов нет"
    finally:
        panel.close()


def test_selecting_tag_disables_branch_actions_and_enables_tag_actions(
    qt_app,
) -> None:
    panel = make_tag_panel()
    requested: list[str] = []
    panel.delete_tag_requested.connect(requested.append)
    try:
        assert panel.select_tag("v1")
        assert panel.selected_tag is not None
        assert panel.selected_tag.name == "v1"
        assert panel.selected_branch is None
        assert panel.delete_tag_action.isEnabled()
        assert panel.push_tag_action.isEnabled()
        assert panel.delete_remote_tag_action.isEnabled()
        assert not panel.switch_branch_action.isEnabled()
        assert not panel.rename_branch_action.isEnabled()
        assert not panel.delete_branch_action.isEnabled()

        panel.delete_tag_action.trigger()

        assert requested == ["v1"]
    finally:
        panel.close()


def test_tag_push_and_remote_delete_require_configured_remote(qt_app) -> None:
    panel = make_tag_panel(with_remote=False)
    try:
        assert panel.select_tag("v1")
        assert panel.delete_tag_action.isEnabled()
        assert not panel.push_tag_action.isEnabled()
        assert not panel.delete_remote_tag_action.isEnabled()
        assert "remote" in panel.push_tag_action.toolTip()
    finally:
        panel.close()


def test_tag_push_and_remote_delete_emit_selected_tag(qt_app) -> None:
    panel = make_tag_panel()
    pushed: list[str] = []
    deleted: list[str] = []
    panel.push_tag_requested.connect(pushed.append)
    panel.delete_remote_tag_requested.connect(deleted.append)
    try:
        assert panel.select_tag("v2")
        panel.push_tag_action.trigger()
        panel.delete_remote_tag_action.trigger()

        assert pushed == ["v2"]
        assert deleted == ["v2"]
    finally:
        panel.close()


def test_create_tag_requires_selected_commit_and_emits_dialog_values(qt_app) -> None:
    panel = make_tag_panel()
    requested: list[tuple[str, str, bool, str]] = []
    panel.create_tag_requested.connect(
        lambda name, commit_hash, annotated, message: requested.append(
            (name, commit_hash, annotated, message)
        )
    )
    commit = make_commit()
    try:
        assert not panel.create_tag_button.isEnabled()
        assert "Выберите коммит" in panel.create_tag_button.toolTip()

        panel.set_selected_commit(commit)
        assert panel.create_tag_button.isEnabled()

        class FakeDialog:
            tag_name = "v3"
            annotated = True
            message = "Subject\n\nbody"

            def exec(self) -> QDialog.DialogCode:
                return QDialog.DialogCode.Accepted

        calls: list[Commit] = []

        def make_dialog(*, commit: Commit) -> FakeDialog:
            calls.append(commit)
            return FakeDialog()

        panel._create_tag_dialog = make_dialog  # type: ignore[method-assign]
        panel.create_tag_button.click()

        assert calls == [commit]
        assert requested == [("v3", commit.hash, True, "Subject\n\nbody")]
    finally:
        panel.close()


def test_tag_context_menu_offers_show_on_graph_and_management_actions(qt_app) -> None:
    panel = make_tag_panel()
    try:
        assert panel.select_tag("v1")
        menu = panel._create_tag_context_menu()
        try:
            actions = menu.actions()
            assert actions[:1] == [panel.show_tag_on_graph_action]
            assert actions[1].isSeparator()
            assert actions[2:] == [
                panel.delete_tag_action,
                panel.push_tag_action,
                panel.delete_remote_tag_action,
            ]
        finally:
            menu.deleteLater()
    finally:
        panel.close()


def test_show_tag_on_graph_emits_full_ref(qt_app) -> None:
    panel = make_tag_panel()
    requested: list[str] = []
    panel.show_tag_on_graph_requested.connect(requested.append)
    try:
        assert panel.select_tag("v2")
        assert panel.show_tag_on_graph_action.isEnabled()
        assert "refs/tags/v2" not in panel.show_tag_on_graph_action.toolTip()
        assert "центре графа" in panel.show_tag_on_graph_action.toolTip()

        panel.show_tag_on_graph_action.trigger()

        assert requested == ["refs/tags/v2"]
    finally:
        panel.close()


def test_show_tag_on_graph_stays_available_while_panel_is_busy(qt_app) -> None:
    panel = make_tag_panel()
    try:
        assert panel.select_tag("v1")
        panel.set_busy(True)

        # Навигация ничего не меняет в Git: занятость блокирует только операции.
        assert panel.show_tag_on_graph_action.isEnabled()
        assert not panel.delete_tag_action.isEnabled()
        assert not panel.push_tag_action.isEnabled()
    finally:
        panel.close()


def test_show_tag_on_graph_is_disabled_without_tag_selection(qt_app) -> None:
    panel = make_tag_panel()
    try:
        assert not panel.show_tag_on_graph_action.isEnabled()
        assert "Выберите тег" in panel.show_tag_on_graph_action.toolTip()

        assert panel.select_tag("v1")
        assert panel.show_tag_on_graph_action.isEnabled()
    finally:
        panel.close()


def test_select_tag_ref_selects_exact_tag_and_expands_collapsed_section(
    qt_app,
) -> None:
    panel = make_tag_panel()
    try:
        tags_group = panel.tree.topLevelItem(2)
        tags_group.setExpanded(False)

        # Оба тега указывают на один коммит: выбор идёт по полному ref.
        assert panel.select_tag_ref("refs/tags/v2")

        assert tags_group.isExpanded()
        assert panel.tree.currentItem() is find_tag_item(panel, "v2")
        assert panel.selected_tag is not None
        assert panel.selected_tag.name == "v2"
        assert not panel.select_tag_ref("refs/tags/missing")
    finally:
        panel.close()
