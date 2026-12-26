from dataclasses import replace

import pytest
from PySide6.QtCore import Qt, QCoreApplication, QEvent
from PySide6.QtGui import QTextCursor
from PySide6.QtWidgets import QWidget
from PySide6.QtTest import QTest

from git_visualizer.domain.models.interactive_rebase import (
    InteractiveRebasePlan, ReplayAction, ReplayGroupMessage, RebasePreview,
    ReplayRow, ReplayStep, message_bytes, native_fixup_message_safe, replay_groups,
)
from git_visualizer.infrastructure.git.replay_phase import approved_plan, read_phase
from git_visualizer.presentation.dialogs.replay_group_message_dialog import GroupMessageDialog
import base64

A,B,C,D,Z = (c*40 for c in "abcd0")


def step(a,o):
    return ReplayStep(action=ReplayAction(a), oid=o)


def preview():
    return RebasePreview(location=None, branch="refs/heads/main", base=Z,
        head=D, published=False, fingerprint="opaque", rows=tuple(
            ReplayRow(oid=o,subject=o[:1],source_message="Message "+o[:1]+"\n") for o in (A,B,C,D)))


def test_drop_does_not_make_or_separate_group():
    rows = (step("drop",D),step("pick",A),step("drop",B),step("squash",C))
    groups = replay_groups(rows)
    assert len(groups) == 1 and groups[0].steps == (rows[1],rows[3])
    with pytest.raises(ValueError,match="first retained"):
        replay_groups((step("drop",D),step("fixup",B)))


def test_requires_message_for_actual_membership():
    p = preview()
    steps = (step("pick",A),step("squash",B),step("fixup",C),step("pick",D))
    group = replay_groups(steps)[0]
    plan = InteractiveRebasePlan(preview=p,steps=steps,messages=(ReplayGroupMessage(steps=group.steps,text="Exact\n"),))
    plan.validate()
    with pytest.raises(ValueError,match="Confirm"):
        replace(plan,steps=(steps[0],steps[1],step("pick",C),steps[3])).validate()
    with pytest.raises(ValueError,match="Confirm"):
        replace(plan,messages=()).validate()


@pytest.mark.parametrize("text",["", " \n ", "x\0", "CR\rLF", "я"*32768+"x"])
def test_message_rejections(text):
    with pytest.raises((ValueError,UnicodeError)):
        message_bytes(text)


def test_message_raw_and_boundary():
    for text in ("\n# snow ☃  \n\n","no terminal LF","я"*32768):
        assert message_bytes(text) == text.encode()
    assert len(message_bytes("я"*32768)) == 65536


@pytest.mark.parametrize("body",[b"\nTitle\n", b"# literal\n",b"Title\n# literal\n",
                                b"Title  \n",b"No newline",b"A\n\n\nB\n",b"Title\x0b\n",b"Title\x0c\n"])
def test_fixup_unsafe_raw_subset(body):
    assert not native_fixup_message_safe(body)


def test_unsafe_anchor_requires_explicit_squash():
    p = preview()
    p = replace(p, rows=(replace(p.rows[0],fixup_safe=False,source_message="\n# literal\n"),*p.rows[1:]))
    steps = (step("pick",A),step("fixup",B),step("pick",C),step("pick",D))
    with pytest.raises(ValueError,match="explicit Squash"):
        InteractiveRebasePlan(preview=p,steps=steps).validate()
    steps = (steps[0],step("squash",B),steps[2],steps[3])
    plan = InteractiveRebasePlan(preview=p,steps=steps,messages=(
        ReplayGroupMessage(steps=steps[:2],text=p.rows[0].source_message),))
    plan.validate()


def test_clean_editor_proof_requires_pending_and_segment(tmp_path):
    steps = [["pick",A],["squash",B],["fixup",C],["drop",D]]
    data = dict(original=[A,B,C,D],steps=steps,phase="installed",branch="refs/heads/main",head=D,base=Z,
        group_messages=[dict(members=steps[:3],text=base64.b64encode(b"Approved\n").decode())])
    path = tmp_path/"rebase-merge"
    path.mkdir()
    content = {"head-name":"refs/heads/main\n","orig-head":D+"\n","onto":Z+"\n",
        "done":f"pick {A}\nsquash {B}\nfixup {C}\n","git-rebase-todo":f"drop {D}\n",
        "msgnum":"3\n","end":"4\n","rewritten-pending":f"{A}\n{B}\n",
        "current-fixups":f"squash {B}\nfixup {C}","message-squash":"native text"}
    for key,val in content.items():
        (path/key).write_bytes(val.encode())
    (tmp_path/"HEAD").write_text(Z+"\n",encoding="ascii")
    phase=read_phase(tmp_path,data)
    assert phase.last_member and not phase.stopped and phase.group.message == b"Approved\n"
    (path/"rewritten-pending").write_bytes(f"{A}\n{D}\n".encode("ascii"))
    with pytest.raises(ValueError,match="pending"):
        read_phase(tmp_path,data)
    (path/"rewritten-pending").write_bytes(f"{A}\n{B}\n".encode("ascii"))
    (path/"current-fixups").write_bytes(f"fixup {C}".encode("ascii"))
    with pytest.raises(ValueError,match="segment"):
        read_phase(tmp_path,data)


def _dispose_dialog(qt_app, dialog, owner):
    # Match the production parent ownership and drain both deferred deletes;
    # do not leave a native widget alive until QApplication shutdown.
    dialog.close()
    dialog.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qt_app.processEvents()
    owner.close()
    owner.deleteLater()
    QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
    qt_app.processEvents()


def test_fixup_group_message_is_read_only(qt_app):
    p = preview()
    group = replay_groups((step("pick",A),step("fixup",B)))[0]
    owner = QWidget()
    dialog = GroupMessageDialog(group, {r.oid:r for r in p.rows}, None, owner)
    try:
        dialog.show()
        qt_app.processEvents()
        assert dialog.editor.isReadOnly() and dialog.editor.toPlainText() == p.rows[0].source_message
        assert not dialog.confirm.isEnabled()
    finally:
        _dispose_dialog(qt_app, dialog, owner)


def test_group_message_dialog_exact_text_and_return(qt_app):
    group = replay_groups((step("pick",A),step("squash",B)))[0]
    rows={r.oid:r for r in preview().rows}
    owner = QWidget()
    dialog=GroupMessageDialog(group,rows,None,owner)
    try:
        dialog.show()
        qt_app.processEvents()
        assert dialog.editor.toPlainText().startswith("Message a")
        text="\n# literal ☃  \n\n"
        dialog.editor.setPlainText(text)
        assert dialog.editor.toPlainText() == text
        assert dialog.confirm.isEnabled()
        dialog.editor.moveCursor(QTextCursor.MoveOperation.End)
        QTest.keyClick(dialog.editor,Qt.Key.Key_Return)
        assert dialog.confirmed_text is None and dialog.editor.toPlainText() == text+"\n"
        dialog.editor.setPlainText("я"*32769)
        assert not dialog.confirm.isEnabled()
        dialog.editor.setPlainText(text)
        dialog.confirm.click()
        assert dialog.confirmed_text == text
    finally:
        _dispose_dialog(qt_app, dialog, owner)
