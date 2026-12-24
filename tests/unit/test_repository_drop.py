"""FR-REPO-15 MIME and directory validation without Git."""
from pathlib import Path

from PySide6.QtCore import QMimeData, QUrl

from git_visualizer.presentation.windows.repository_drop import (
    DropProgress, LIMIT, MAX_DROP_ITEMS, NETWORK, NOT_FILE_URL, NOT_URI_LIST,
    read_drop_batch,
)
from git_visualizer.application.services.drop_paths import FILE, MISSING


def mime_urls(*urls):
    mime = QMimeData()
    mime.setUrls([u if isinstance(u, QUrl) else QUrl.fromLocalFile(str(u)) for u in urls])
    return mime


def test_directory_mime_keeps_order_and_decodes_spaces_and_cyrillic(qt_app, tmp_path):
    a = tmp_path / "Работа с Git"
    b = tmp_path / "other # directory"
    a.mkdir()
    b.mkdir()
    batch = read_drop_batch(mime_urls(a, b, a))
    assert batch.allowed
    assert tuple(Path(p) for p in batch.paths) == (a, b, a)
    assert batch.skipped == ()
    full = read_drop_batch(mime_urls(*([a] * MAX_DROP_ITEMS)))
    assert full.allowed and len(full.paths) == 12 and not full.skipped


def test_mixed_mime_rejects_files_urls_unc_and_missing(qt_app, tmp_path):
    folder = tmp_path / "folder"
    folder.mkdir()
    file = folder / "file.txt"
    file.write_text("untouched")
    batch = read_drop_batch(mime_urls(
        file, QUrl("https://example.invalid/repo"), QUrl("file://unreachable.invalid/share/folder"),
        tmp_path / "missing", folder, QUrl("ftp://example.invalid/a"),
    ))
    assert batch.allowed and tuple(map(Path, batch.paths)) == (folder,)
    assert batch.skipped == (FILE, NOT_FILE_URL, NETWORK, MISSING, NOT_FILE_URL)
    assert file.read_text() == "untouched"


def test_reject_whole_oversize_package_before_any_directory_validation(qt_app, tmp_path, monkeypatch):
    folder = tmp_path / "folder"
    folder.mkdir()
    def must_not_call(_):
        raise AssertionError("stat before input cap")
    monkeypatch.setattr("git_visualizer.presentation.windows.repository_drop.validate_dropped_directory", must_not_call)
    assert MAX_DROP_ITEMS == 12
    batch = read_drop_batch(mime_urls(*([folder] * 13)))
    assert not batch.allowed and batch.skipped == (LIMIT,) * 13
    assert "13" in DropProgress(batch, None).summary()


def test_text_and_command_not_treated_as_paths(qt_app, tmp_path):
    mime = QMimeData()
    mime.setText(str(tmp_path) + "\n" + "git clone https://example.invalid/foo")
    assert read_drop_batch(mime).skipped == (NOT_URI_LIST,)
    assert not read_drop_batch(mime).allowed
