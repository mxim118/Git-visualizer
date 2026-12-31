"""Unit-тесты overlay сравнения коммитов A/B (FR-DIFF-09)."""

from datetime import datetime, timezone

from git_visualizer.domain.enums import FileChangeType
from git_visualizer.domain.models import (
    Commit,
    CommitComparison,
    ComparedFile,
    DiffSummary,
    FileChange,
)
from git_visualizer.presentation.widgets.comparison_overlay import ComparisonOverlay

NOW = datetime(2024, 1, 1, 12, 0, tzinfo=timezone.utc)
BASE = "a1b2c3d" + "0" * 33
TARGET = "e4f5a6b" + "0" * 33


def make_commit(commit_hash: str, subject: str) -> Commit:
    return Commit(
        hash=commit_hash,
        short_hash=commit_hash[:7],
        parent_hashes=(),
        author_name="Author",
        author_email="author@example.com",
        authored_at=NOW,
        committer_name="Committer",
        committer_email="committer@example.com",
        committed_at=NOW,
        subject=subject,
        body="",
    )


BASE_COMMIT = make_commit(BASE, "Base commit")
TARGET_COMMIT = make_commit(TARGET, "Target commit")


def compared(
    path: str,
    *,
    additions: int | None,
    deletions: int | None,
    change_type: FileChangeType = FileChangeType.MODIFIED,
    old_path: str | None = None,
) -> ComparedFile:
    return ComparedFile(
        change=FileChange(path=path, change_type=change_type, old_path=old_path),
        additions=additions,
        deletions=deletions,
    )


COMPARISON = CommitComparison(
    files=(
        compared(
            "новый файл.txt",
            additions=5,
            deletions=2,
            change_type=FileChangeType.RENAMED,
            old_path="старый файл.txt",
        ),
        compared("image.bin", additions=None, deletions=None),
    ),
    summary=DiffSummary(
        changed_files=2, additions=5, deletions=2, binary_files=1
    ),
)


def test_initial_overlay_is_hidden(qt_app) -> None:
    overlay = ComparisonOverlay()

    assert overlay.isHidden()
    assert overlay.files == ()
    assert overlay.selected_file is None


def test_loading_state_shows_direction_and_blocks_diff(qt_app) -> None:
    overlay = ComparisonOverlay()

    overlay.show_loading(BASE_COMMIT, TARGET_COMMIT)

    assert not overlay.isHidden()
    assert overlay.is_loading
    assert "A (base): a1b2c3d" in overlay.base_label.text()
    assert "B (target): e4f5a6b" in overlay.target_label.text()
    assert "A → B" in overlay.title_label.text()
    assert "Сравнение коммитов" in overlay.status_label.text()
    assert not overlay.open_diff_button.isEnabled()
    assert "родител" not in overlay.base_label.text().lower()
    overlay.close()


def test_success_state_shows_files_stats_and_binary_separately(qt_app) -> None:
    overlay = ComparisonOverlay()

    overlay.show_comparison(BASE_COMMIT, TARGET_COMMIT, COMPARISON)

    assert not overlay.isHidden()
    assert overlay.files == COMPARISON.files
    assert overlay.files_tree.topLevelItemCount() == 2
    renamed = overlay.files_tree.topLevelItem(0)
    assert renamed.text(0) == "старый файл.txt → новый файл.txt"
    assert renamed.text(1) == "переименован"
    assert renamed.text(2) == "5"
    assert renamed.text(3) == "2"
    assert renamed.text(4) == ""
    binary = overlay.files_tree.topLevelItem(1)
    assert binary.text(2) == "—"
    assert binary.text(3) == "—"
    assert binary.text(4) == "да"
    assert "Файлов: 2" in overlay.summary_label.text()
    assert "Добавлено строк: 5" in overlay.summary_label.text()
    assert "Удалено строк: 2" in overlay.summary_label.text()
    assert "Бинарных файлов: 1" in overlay.summary_label.text()
    assert not overlay.open_diff_button.isEnabled()
    overlay.close()


def test_selecting_file_enables_diff_and_emits_it(qt_app) -> None:
    overlay = ComparisonOverlay()
    overlay.show_comparison(BASE_COMMIT, TARGET_COMMIT, COMPARISON)
    emitted: list[ComparedFile] = []
    overlay.file_diff_requested.connect(emitted.append)
    try:
        overlay.files_tree.setCurrentItem(overlay.files_tree.topLevelItem(0))
        assert overlay.selected_file is not None
        assert overlay.open_diff_button.isEnabled()

        overlay.open_diff_button.click()
        assert emitted == [COMPARISON.files[0]]
    finally:
        overlay.close()


def test_empty_comparison_shows_no_changes(qt_app) -> None:
    empty = CommitComparison(
        files=(),
        summary=DiffSummary(
            changed_files=0, additions=0, deletions=0, binary_files=0
        ),
    )
    overlay = ComparisonOverlay()

    overlay.show_comparison(BASE_COMMIT, TARGET_COMMIT, empty)

    assert overlay.files_tree.topLevelItemCount() == 0
    assert overlay.summary_label.text() == "Изменений нет"
    assert not overlay.open_diff_button.isEnabled()
    overlay.close()


def test_error_state_is_visible_and_clears_previous_files(qt_app) -> None:
    overlay = ComparisonOverlay()
    overlay.show_comparison(BASE_COMMIT, TARGET_COMMIT, COMPARISON)

    overlay.show_error(BASE_COMMIT, TARGET_COMMIT, "Не удалось сравнить коммиты.")

    assert overlay.files_tree.topLevelItemCount() == 0
    assert overlay.summary_label.text() == ""
    assert "Не удалось сравнить" in overlay.status_label.text()
    from git_visualizer.presentation.theme import colors
    assert colors()["delete_text"] in overlay.status_label.styleSheet()
    overlay.close()


def test_escape_hides_overlay_and_requests_close(qt_app) -> None:
    overlay = ComparisonOverlay()
    overlay.show_comparison(BASE_COMMIT, TARGET_COMMIT, COMPARISON)
    calls: list[bool] = []
    overlay.close_requested.connect(lambda: calls.append(True))

    # В offscreen-сеансе окно не активируется, поэтому проверяем срабатывание
    # самой клавиши Esc по сигналу shortcut (в GUI-тесте — реальный QTest).
    overlay._escape_shortcut.activated.emit()

    assert overlay.isHidden()
    assert calls == [True]


def test_reset_clears_state(qt_app) -> None:
    overlay = ComparisonOverlay()
    overlay.show_comparison(BASE_COMMIT, TARGET_COMMIT, COMPARISON)

    overlay.reset()

    assert overlay.isHidden()
    assert overlay.files == ()
    assert overlay.base_commit is None
    assert overlay.target_commit is None
    assert overlay.files_tree.topLevelItemCount() == 0
    assert overlay.base_label.text() == ""


# --- DiffOverlay: отдельный вход для сравнения A/B (FR-DIFF-10) ---


def test_comparison_diff_shows_direction_and_base_commit(qt_app) -> None:
    from git_visualizer.domain.models import Diff
    from git_visualizer.presentation.widgets.diff_overlay import DiffOverlay

    overlay = DiffOverlay()
    diff = Diff(
        path="file.txt",
        text="diff --git a/file.txt b/file.txt\n-old\n+new\n",
        base_commit_hash=BASE,
    )
    try:
        overlay.show_comparison_diff(
            BASE_COMMIT,
            TARGET_COMMIT,
            FileChange(path="file.txt", change_type=FileChangeType.MODIFIED),
            diff,
        )

        header = overlay.diff_view.header_label.text()
        base_text = overlay.diff_view.base_label.text()
        assert "A (a1b2c3d) → B (e4f5a6b)" in header
        assert (
            "A → B: показано изменение файла от a1b2c3d к e4f5a6b"
            in base_text
        )
        assert "родител" not in header.lower()
        assert "родител" not in base_text.lower()
        assert "+new" in overlay.diff_view.text
    finally:
        overlay.close()


def test_comparison_diff_binary_and_truncated_use_existing_notices(qt_app) -> None:
    from git_visualizer.domain.models import Diff
    from git_visualizer.presentation.widgets.diff_overlay import DiffOverlay

    overlay = DiffOverlay()
    binary = Diff(path="image.bin", text="", is_binary=True, base_commit_hash=BASE)
    try:
        overlay.show_comparison_diff(
            BASE_COMMIT,
            TARGET_COMMIT,
            FileChange(path="image.bin", change_type=FileChangeType.MODIFIED),
            binary,
        )
        assert "Бинарный файл" in overlay.diff_view.message_text

        truncated = Diff(
            path="file.txt",
            text="line1\n",
            is_truncated=True,
            base_commit_hash=BASE,
        )
        overlay.show_comparison_diff(
            BASE_COMMIT,
            TARGET_COMMIT,
            FileChange(path="file.txt", change_type=FileChangeType.MODIFIED),
            truncated,
        )
        assert "обрезан" in overlay.diff_view.notice_text
    finally:
        overlay.close()


def test_comparison_diff_loading_and_error_keep_ab_base(qt_app) -> None:
    from git_visualizer.presentation.widgets.diff_overlay import DiffOverlay

    overlay = DiffOverlay()
    change = FileChange(path="old.txt", change_type=FileChangeType.DELETED)
    try:
        overlay.show_comparison_loading(BASE_COMMIT, TARGET_COMMIT, change)
        assert "Загрузка diff" in overlay.diff_view.message_text
        assert "A → B" in overlay.diff_view.base_label.text()

        overlay.show_comparison_error(
            BASE_COMMIT, TARGET_COMMIT, change, "Не удалось загрузить diff."
        )
        assert "Не удалось" in overlay.diff_view.message_text
        assert "родител" not in overlay.diff_view.base_label.text().lower()
    finally:
        overlay.close()

