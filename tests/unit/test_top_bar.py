"""TopBar: выбор remote, доступность кнопок и индикация сетевых операций."""

from pathlib import Path

from PySide6.QtWidgets import QFrame

from git_visualizer.domain.models import (
    BranchTrackingStatus,
    Remote,
    Repository,
)
from git_visualizer.presentation.widgets.top_bar import TopBar

HEAD = "a" * 40


def repository(
    *, branch: str | None = "main", head: str | None = HEAD
) -> Repository:
    return Repository(
        path=Path("C:/projects/repo"), name="repo", current_branch=branch, head_commit=head
    )


def test_remote_actions_are_disabled_before_remotes_are_known(qt_app) -> None:
    bar = TopBar()

    bar.set_repository(repository())

    assert not bar.fetch_button.isEnabled()
    assert not bar.pull_button.isEnabled()
    assert not bar.push_button.isEnabled()
    assert bar.selected_remote is None


def test_remotes_fill_combo_and_enable_actions(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_remotes(
        (
            Remote(name="fork", fetch_url="git@example.com:me/fork.git"),
            Remote(name="origin", fetch_url="https://example.com/r.git"),
        )
    )

    assert bar.remote_names == ("fork", "origin")
    assert bar.remote_combo.count() == 2
    # origin выбирается по умолчанию, если он есть.
    assert bar.selected_remote == "origin"
    assert bar.fetch_button.isEnabled()
    assert bar.pull_button.isEnabled()
    assert bar.push_button.isEnabled()


def test_selected_remote_is_preserved_when_remotes_are_reloaded(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"), Remote(name="fork")))

    bar.remote_combo.setCurrentIndex(bar.remote_combo.findText("fork"))
    bar.set_remotes((Remote(name="fork"), Remote(name="origin")))

    assert bar.selected_remote == "fork"


def test_no_remotes_disables_actions_with_clear_tooltips(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_remotes(())

    assert not bar.fetch_button.isEnabled()
    assert "ни один remote" in bar.fetch_button.toolTip()
    assert not bar.push_button.isEnabled()


def test_fetch_tags_is_an_explicit_one_shot_menu_action(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))
    requests = []
    bar.fetch_requested.connect(requests.append)

    assert "--tags" not in bar.fetch_button.toolTip()
    assert "git fetch origin --tags" in bar.fetch_options_button.toolTip()
    assert bar.fetch_options_button.menu().actions() == [bar.fetch_tags_action]
    assert bar.fetch_tags_action.text() == "Fetch с тегами"
    assert not bar.fetch_tags_action.isCheckable()

    bar.fetch_button.click()
    bar.fetch_tags_action.trigger()
    bar.fetch_button.click()
    assert requests == [False, True, False]


def test_fetch_split_menu_requires_remote_and_respects_busy_and_clear(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes(())
    assert not bar.fetch_options_button.isEnabled()
    assert not bar.fetch_tags_action.isEnabled()

    bar.set_remotes((Remote(name="origin"),))
    assert bar.fetch_options_button.isEnabled()
    assert bar.fetch_tags_action.isEnabled()
    bar.set_busy(True)
    assert not bar.fetch_button.isEnabled()
    assert not bar.fetch_options_button.isEnabled()
    assert not bar.fetch_tags_action.isEnabled()
    bar.set_busy(False)
    assert bar.fetch_tags_action.isEnabled()

    bar.clear()
    assert not bar.fetch_options_button.isEnabled()
    assert not bar.fetch_tags_action.isEnabled()


def test_fetch_button_and_arrow_share_the_split_group(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))

    assert bar.fetch_group.objectName() == "fetch_group"
    assert bar.fetch_group.frameShape() == QFrame.Shape.NoFrame
    assert bar.fetch_group.isAncestorOf(bar.fetch_options_button)
    assert bar.fetch_group.isAncestorOf(bar.fetch_button)
    assert not bar.fetch_group.isAncestorOf(bar.pull_button)
    assert bar.fetch_group.layout().indexOf(bar.fetch_options_button) == bar.fetch_group.layout().indexOf(bar.fetch_button) + 1


def test_detached_head_and_unborn_repository_disable_pull_and_push(qt_app) -> None:
    bar = TopBar()
    bar.set_remotes((Remote(name="origin"),))

    bar.set_repository(repository(branch=None))
    assert not bar.pull_button.isEnabled()
    assert not bar.push_button.isEnabled()
    assert "detached HEAD" in bar.pull_button.toolTip()

    bar.set_repository(repository(head=None))
    assert not bar.pull_button.isEnabled()
    assert not bar.push_button.isEnabled()
    assert "нет коммитов" in bar.pull_button.toolTip()


def test_busy_state_blocks_all_actions_and_shows_message(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))

    bar.set_busy(True, "Fetch «origin»: выполняется…")

    assert not bar.fetch_button.isEnabled()
    assert not bar.pull_button.isEnabled()
    assert not bar.push_button.isEnabled()
    assert not bar.refresh_button.isEnabled()
    assert not bar.status_label.isHidden()
    assert "Fetch" in bar.status_label.text()

    bar.set_busy(False)
    assert bar.fetch_button.isEnabled()


def test_remote_result_survives_busy_cycle(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))

    bar.set_busy(True, "Push: выполняется…")
    bar.show_remote_result("Push «main»: выполнено.", details="To origin")
    bar.set_busy(False)

    assert not bar.remote_status_label.isHidden()
    assert bar.remote_status_label.full_text() == "Push «main»: выполнено."
    assert bar.remote_status_label.text().startswith("Push «main»")
    assert bar.remote_status_label.toolTip() == "To origin"

    bar.clear_remote_status()
    assert bar.remote_status_label.isHidden()


def test_transient_remote_status_is_cancelled_by_new_progress(qt_app) -> None:
    bar = TopBar()
    try:
        bar.set_busy(True,phrases=("Читаем историю","Ждём ответ Git"))
        assert bar.status_label.loading
        bar.show_remote_progress("Fetch…",phrases=("Получаем обновления","Ждём ответ Git"))
        assert bar.remote_status_label.loading and bar.status_label.isHidden()
        bar.set_busy(False)
        bar.show_remote_result("Fetch выполнен",transient=True)
        assert not bar.remote_status_label.loading and bar._remote_expiry.isActive()
        bar.show_remote_progress("Pull…",phrases=("Получаем изменения","Ждём ответ Git"))
        assert not bar._remote_expiry.isActive() and bar.remote_status_label.loading
        bar.show_remote_result("Ошибка Pull",error=True,transient=True)
        assert not bar._remote_expiry.isActive() and not bar.remote_status_label.loading
        assert not bar.remote_status_label.isHidden()
    finally:
        bar.close()


def test_remote_status_short_text_keeps_full_text_in_tooltip(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))

    progress = "Удаление удалённой ветки «feature» на remote «origin»…"
    bar.show_remote_progress(progress, short_text="Удаление ветки…")

    assert bar.remote_status_label.text() == "Удаление ветки…"
    assert bar.remote_status_label.toolTip() == progress

    result = "Ветка «origin/feature» удалена на remote."
    bar.show_remote_result(
        result, short_text="Ветка удалена", details="To origin"
    )

    assert bar.remote_status_label.text() == "Ветка удалена"
    tooltip = bar.remote_status_label.toolTip()
    assert result in tooltip
    assert "To origin" in tooltip


def test_long_remote_status_does_not_widen_top_bar(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))
    bar.resize(900, 40)
    bar.show()
    bar.show_remote_progress("Удаление ветки…", short_text="Удаление ветки…")
    bar.set_busy(True, "Операция…")
    qt_app.processEvents()
    baseline = bar.minimumSizeHint().width()

    bar.show_remote_progress(
        "Удаление удалённой ветки " * 40,
        short_text="Удаление удалённой ветки " * 40,
    )
    bar.set_busy(True, "Очень длинное сообщение о выполнении операции " * 40)
    qt_app.processEvents()

    assert bar.minimumSizeHint().width() == baseline
    assert bar.remote_status_label.minimumSizeHint().width() == 0
    assert bar.status_label.minimumSizeHint().width() == 0
    assert bar.remote_status_label.text().endswith("…")
    assert bar.status_label.text().endswith("…")


def test_buttons_emit_signals(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))
    calls: list[str] = []
    bar.fetch_requested.connect(lambda tags: calls.append("fetch-tags" if tags else "fetch"))
    bar.pull_requested.connect(lambda: calls.append("pull"))
    bar.push_requested.connect(lambda: calls.append("push"))

    bar.fetch_button.click()
    bar.pull_button.click()
    bar.push_button.click()

    assert calls == ["fetch", "pull", "push"]


def test_remote_settings_button_requires_open_repository(qt_app) -> None:
    bar = TopBar()

    assert not bar.remote_settings_button.isEnabled()
    assert bar.remote_settings_button.text() == "Настройки remote"

    bar.set_repository(repository())

    assert bar.remote_settings_button.isEnabled()
    assert "Git CLI" in bar.remote_settings_button.toolTip()


def test_remote_settings_button_is_available_without_remotes(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_remotes(())

    # Даже без remote окно настроек нужно, чтобы добавить первый remote.
    assert bar.remote_settings_button.isEnabled()
    assert not bar.fetch_button.isEnabled()


def test_remote_settings_button_is_disabled_while_busy_and_emits_signal(
    qt_app,
) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    calls: list[bool] = []
    bar.remote_settings_requested.connect(lambda: calls.append(True))

    bar.set_busy(True, "Операция Git…")
    assert not bar.remote_settings_button.isEnabled()

    bar.set_busy(False)
    bar.remote_settings_button.click()

    assert calls == [True]


def test_clear_disables_remote_settings_button(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.clear()

    assert not bar.remote_settings_button.isEnabled()
    assert "не открыт" in bar.remote_settings_button.toolTip()


def test_identity_button_requires_open_repository(qt_app) -> None:
    bar = TopBar()

    assert not bar.identity_settings_button.isEnabled()
    assert bar.identity_settings_button.text() == "Git Identity"

    bar.set_repository(repository())

    assert bar.identity_settings_button.isEnabled()
    assert "Local, Global" in bar.identity_settings_button.toolTip()


def test_identity_button_works_without_remotes_and_emits_signal(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes(())
    calls: list[bool] = []
    bar.identity_settings_requested.connect(lambda: calls.append(True))

    assert bar.identity_settings_button.isEnabled()
    bar.identity_settings_button.click()

    assert calls == [True]


def test_identity_button_is_disabled_while_busy_and_cleared(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_busy(True, "Операция Git…")
    assert not bar.identity_settings_button.isEnabled()

    bar.set_busy(False)
    assert bar.identity_settings_button.isEnabled()

    bar.clear()
    assert not bar.identity_settings_button.isEnabled()
    assert "не открыт" in bar.identity_settings_button.toolTip()


def test_clear_resets_remotes_and_status(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_remotes((Remote(name="origin"),))
    bar.show_remote_result("Fetch «origin»: выполнено.")

    bar.clear()

    assert bar.remote_combo.count() == 0
    assert bar.selected_remote is None
    assert bar.remote_status_label.isHidden()
    assert bar.branch_tracking_label.isHidden()
    assert not bar.fetch_button.isEnabled()


# --- Ahead/Behind текущей ветки (FR-BRANCH-11) ---


def tracking(ahead: int = 2, behind: int = 3) -> BranchTrackingStatus:
    return BranchTrackingStatus(
        local_branch="main",
        upstream="origin/main",
        ahead_count=ahead,
        behind_count=behind,
    )


def test_tracking_label_is_hidden_until_data_is_loaded(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    assert bar.branch_tracking_label.isHidden()


def test_tracking_label_is_right_of_the_current_branch_name(qt_app) -> None:
    bar = TopBar()

    layout = bar.layout()
    assert layout is not None
    assert layout.indexOf(bar.branch_tracking_label) == (
        layout.indexOf(bar.branch_label) + 1
    )


def test_tracking_label_shows_ahead_and_behind(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_branch_tracking(upstream="origin/main", status=tracking())

    assert not bar.branch_tracking_label.isHidden()
    assert bar.branch_tracking_label.text() == "↑ 2  ↓ 3"
    assert "origin/main" in bar.branch_tracking_label.toolTip()
    assert "последнего Fetch" in bar.branch_tracking_label.toolTip()


def test_tracking_label_shows_explicit_zero_zero(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_branch_tracking(upstream="origin/main", status=tracking(0, 0))

    assert bar.branch_tracking_label.text() == "↑ 0  ↓ 0"
    assert "0/0" not in bar.branch_tracking_label.text()


def test_tracking_label_shows_missing_upstream_state(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_branch_tracking(upstream=None, status=None)

    assert bar.branch_tracking_label.text() == "Нет upstream"
    assert "не настроен" in bar.branch_tracking_label.toolTip()
    assert "↑ 0" not in bar.branch_tracking_label.text()


def test_tracking_label_shows_gone_upstream_state(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_branch_tracking(
        upstream="origin/main", status=None, upstream_exists=False
    )

    assert bar.branch_tracking_label.text() == "Upstream недоступен"
    assert "origin/main" in bar.branch_tracking_label.toolTip()
    assert "Fetch" in bar.branch_tracking_label.toolTip()
    assert "↑ 0" not in bar.branch_tracking_label.text()


def test_tracking_label_shows_count_failure_state(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())

    bar.set_branch_tracking(upstream="origin/main", status=None)

    assert bar.branch_tracking_label.text() == "↑ —  ↓ —"
    assert "Не удалось получить" in bar.branch_tracking_label.toolTip()
    assert "↑ 0" not in bar.branch_tracking_label.text()


def test_new_repository_hides_stale_tracking_until_reloaded(qt_app) -> None:
    bar = TopBar()
    bar.set_repository(repository())
    bar.set_branch_tracking(upstream="origin/main", status=tracking())

    bar.set_repository(repository(branch="dev"))

    assert bar.branch_tracking_label.isHidden()
    assert bar.branch_tracking_label.text() == ""


# --- точка сравнения A (FR-DIFF-09) ---


def test_compare_base_indicator_is_hidden_until_point_is_selected(qt_app) -> None:
    bar = TopBar()

    assert bar.compare_base_hash is None
    assert bar.compare_base_indicator.isHidden()


def test_compare_base_indicator_shows_short_hash_and_full_tooltip(qt_app) -> None:
    bar = TopBar()
    commit_hash = "a1b2c3d4e5f60718293a4b5c6d7e8f9012345678"

    bar.set_compare_base(commit_hash)

    assert bar.compare_base_hash == commit_hash
    assert bar.compare_base_label.text() == "A: a1b2c3d"
    assert commit_hash in bar.compare_base_label.toolTip()
    assert not bar.compare_base_indicator.isHidden()
    assert (
        bar.compare_base_label.text().count(commit_hash) == 0
    ), "в компактной метке только короткий hash"


def test_compare_base_reset_button_emits_signal(qt_app) -> None:
    bar = TopBar()
    bar.set_compare_base("a" * 40)
    calls: list[bool] = []
    bar.compare_base_reset_requested.connect(lambda: calls.append(True))

    bar.compare_base_reset_button.click()

    assert calls == [True]


def test_clear_hides_compare_base_indicator(qt_app) -> None:
    bar = TopBar()
    bar.set_compare_base("a" * 40)

    bar.clear()

    assert bar.compare_base_hash is None
    assert bar.compare_base_indicator.isHidden()
    assert bar.compare_base_label.text() == ""


def test_compare_base_indicator_follows_identity_button_in_layout(qt_app) -> None:
    bar = TopBar()
    layout = bar.layout()
    assert layout is not None

    assert layout.indexOf(bar.compare_base_indicator) == (
        layout.indexOf(bar.identity_settings_button) + 1
    )
