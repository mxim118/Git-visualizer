import os
from threading import Event
import pytest
from PySide6.QtWidgets import QMessageBox

from git_visualizer.domain.models.worktree_file import ProtectedFileError
from .test_git_config import D, apply
from .test_gui_git_config import choose, show_config
from .test_gui_main_flow import wait_until
from .test_lfs import fixture, entry, before
from .test_repository_tabs import window, ui_open

pytestmark = pytest.mark.skipif(os.name != "nt", reason="Windows native protected file writer")


def test_lfs_restore_rejects_config_write_after_inspection(fixture, git):
    root, svc, loc, payload, raw, cache = fixture
    cache.parent.mkdir(parents=True)
    cache.write_bytes(payload)
    item = entry(svc, loc)
    old = svc.detail_lfs(loc, item, lambda: True)
    assert old.ready, old.reason
    old_metadata = before(root)
    config = svc.read_allowed_config(loc)
    result = apply(svc, loc, config, D, 15)
    assert result.verified and result.writer_attempted
    changed = before(root)
    assert changed[:2] == old_metadata[:2] and changed[3:] == old_metadata[3:]
    assert changed[2] != old_metadata[2]
    with pytest.raises(ProtectedFileError, match=r"[Ии]зменились|[Ии]зменился|[Ии]зменилось"):
        svc.restore_lfs(loc, old, lambda: True, lambda: None)
    assert (root / item.path).read_bytes() == raw
    assert before(root) == changed
    fresh = svc.detail_lfs(loc, item, lambda: True)
    assert fresh.ready, fresh.reason
    assert svc.restore_lfs(loc, fresh, lambda: True, lambda: None).state == "Материализован"
    assert (root / item.path).read_bytes() == payload
    assert (root / "ab.bin").read_bytes() == raw and cache.read_bytes() == payload
    assert before(root) == changed


def show_lfs(win, qt_app, pane, path):
    win.actions["lfs"].trigger()
    d = pane._lfs_dialog
    assert d is not None
    wait_until(qt_app, lambda: d.overview is not None and not d.busy
               and not win.runner.active_tasks(), timeout=45)
    d.table.setCurrentCell(next(i for i, e in enumerate(d.overview.entries) if e.path == path), 0)
    d.inspect_button.click()
    wait_until(qt_app, lambda: d.detail is not None and not d.busy
               and not win.runner.active_tasks(), timeout=45)
    return d


def test_gui_config_and_lfs_share_common_guard_and_invalidate_linked_preview(
        window, qt_app, monkeypatch, fixture, git, tmp_path):
    win, errors = window
    root, svc, loc, payload, raw, cache = fixture
    cache.parent.mkdir(parents=True)
    cache.write_bytes(payload)
    child_path = tmp_path / "linked"
    git(root, "worktree", "add", "--detach", str(child_path))
    ui_open(win, qt_app, monkeypatch, root, 1)
    parent = win.active_pane
    lfs = show_lfs(win, qt_app, parent, "a[b].bin")
    assert lfs.detail.ready and lfs.restore_button.isEnabled()
    # Tab change cancels a permit, but does not silently keep a detail valid
    # after another worktree changes the common configuration.
    ui_open(win, qt_app, monkeypatch, child_path, 2)
    child = win.active_pane
    assert child.controller.location.common_dir.key == parent.controller.location.common_dir.key
    d = show_config(win, qt_app, child)
    choose(d, 18)
    monkeypatch.setattr(QMessageBox, "question", lambda *a, **kw: QMessageBox.StandardButton.Yes)
    d.save_button.click()
    wait_until(qt_app, lambda: not d._busy and d.snapshot is not None
               and d.snapshot.row(D).local.value == 18 and not win.runner.active_tasks(), timeout=45)
    assert lfs.detail is None and not lfs.details and not lfs.restore_button.isEnabled()
    assert (root / "a[b].bin").read_bytes() == raw
    d.close()
    win.tab_bar.setCurrentIndex(0)
    lfs.refresh_button.click()
    wait_until(qt_app, lambda: not lfs.busy and not win.runner.active_tasks(), timeout=45)
    lfs = show_lfs(win, qt_app, parent, "a[b].bin")
    assert lfs.detail.ready
    d = show_config(win, qt_app, parent)
    choose(d, 19)
    old_metadata = before(root)
    service = parent.controller._repository_service
    original = service.apply_local_config
    entered, release = Event(), Event()
    def held(*args, **kwargs):
        entered.set()
        if not release.wait(50):
            raise RuntimeError("Test config writer timed out")
        return original(*args, **kwargs)
    monkeypatch.setattr(service, "apply_local_config", held)
    try:
        d.save_button.click()
        wait_until(qt_app, entered.is_set, timeout=8)
        writer = next(t for t in win.runner.active_tasks() if t.name == "git-config-write")
        assert f"git-common:{child.controller.location.common_dir.key}" in writer.resources
        lfs.restore_button.click()
        assert not lfs.busy and not any(t.name == "lfs-restore" for t in win.runner.active_tasks())
        assert (root / "a[b].bin").read_bytes() == raw and before(root) == old_metadata
    finally:
        release.set()
    wait_until(qt_app, lambda: not d._busy and d.snapshot is not None
               and d.snapshot.row(D).local.value == 19 and not win.runner.active_tasks(), timeout=55)
    monkeypatch.setattr(service, "apply_local_config", original)
    assert lfs.detail is None and not lfs.restore_button.isEnabled()
    d.close()
    # A fresh proof can still restore the file after the coordinated write.
    lfs.refresh_button.click()
    wait_until(qt_app, lambda: not lfs.busy and not win.runner.active_tasks(), timeout=45)
    lfs = show_lfs(win, qt_app, parent, "a[b].bin")
    assert lfs.detail.ready and lfs.restore_button.isEnabled()
    meta = before(root)
    lfs.restore_button.click()
    wait_until(qt_app, lambda: not lfs.busy and not win.runner.active_tasks(), timeout=120)
    assert (root / "a[b].bin").read_bytes() == payload, lfs.message.text()
    assert before(root) == meta and cache.read_bytes() == payload
    assert (root / "ab.bin").read_bytes() == raw and (child_path / "a[b].bin").read_bytes() == raw
    assert not errors
    lfs.close()
