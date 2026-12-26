from dataclasses import replace

import pytest

from git_visualizer.domain.models.interactive_rebase import (
    InteractiveRebasePlan, ReplayAction, ReplayRow, ReplayStep, RebasePreview,
)
from git_visualizer.infrastructure.git.replay_helper import parse_todo
from git_visualizer.infrastructure.git.replay_safety import validate_path, verify_preservable
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable


A, B, C = "a"*40, "b"*40, "c"*40
preview = RebasePreview(location=None, branch="refs/heads/main", base=C, head=B,
    rows=(ReplayRow(oid=A, subject="A"), ReplayRow(oid=B, subject="B")),
    published=False, fingerprint="opaque")


def entry(oid, action=ReplayAction.PICK):
    return ReplayStep(oid=oid, action=action)


def test_plan_reorder_drop():
    plan = InteractiveRebasePlan(preview=preview, steps=(entry(B), entry(A, ReplayAction.DROP)))
    plan.validate()


@pytest.mark.parametrize("steps", [
    (entry(A), entry(B)), (entry(A), entry(A)), (entry(A),),
    (entry(A), entry(C)), (entry(A, ReplayAction.DROP), entry(B, ReplayAction.DROP)),
    (entry(A, "exec"), entry(B)),
])
def test_bad_plan(steps):
    with pytest.raises(ValueError):
        InteractiveRebasePlan(preview=preview, steps=steps).validate()


@pytest.mark.parametrize("text", [b"exec true\n", b"pick HEAD\n", b"merge abcdef\n", b"reword abcdef\n",
                                       b"pick abcdef\0\n", b"drop abcdef\n"])
def test_wrong_editor_todo(text):
    with pytest.raises(ValueError):
        parse_todo(text)


def test_subject_is_data():
    assert parse_todo(f"pick {A} # exec true\n# comment\np {B} label\n".encode()) == (
        ("pick", A), ("pick", B))


@pytest.mark.parametrize("raw", [b".git/config", b"git~1/config", b"../secret", b"file:stream",
                                      b"path/con.txt", b"path/x.", b"path//x", b"a\\b"])
def test_unaddressable_windows_path(raw):
    with pytest.raises(GitLocalReadUnavailable):
        validate_path(raw)


@pytest.mark.parametrize("raw", [b"\nleading\n", b"text  \n", b"\x00\n", b"text\r\n", b"x\n\n",
                                  b"x"*65537+b"\n"])
def test_nonrepresentable_message(raw):
    with pytest.raises(GitLocalReadUnavailable):
        verify_preservable(raw)


def test_unicode_literal_message():
    verify_preservable("Заголовок\n\n# literal\n".encode())


def test_unsafe_message_requires_explicit_drop():
    p = replace(preview, rows=(replace(preview.rows[0], message_safe=False), preview.rows[1]))
    with pytest.raises(ValueError, match="message"):
        InteractiveRebasePlan(preview=p, steps=(entry(B), entry(A))).validate()
    InteractiveRebasePlan(preview=p, steps=(entry(B), entry(A, ReplayAction.DROP))).validate()


def test_fixed_early_helper_rejects_missing_approval(tmp_path):
    import subprocess
    import sys
    result = subprocess.run([sys.executable, "-I", "-m", "git_visualizer.main",
                             "--internal-git-helper", "sequence", str(tmp_path/"arbitrary")],
                            capture_output=True, timeout=10)
    assert result.returncode == 2 and not result.stdout and not result.stderr
    assert not (tmp_path/"arbitrary").exists()
