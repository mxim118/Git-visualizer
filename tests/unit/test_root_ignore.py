import codecs
import os
import subprocess

import pytest

from git_visualizer.domain.models.root_ignore import IgnoreText, IGNORE_BYTES
from git_visualizer.domain.models.worktree_file import ProtectedFileError
from git_visualizer.infrastructure.git import protected_file as fs
from git_visualizer.infrastructure.git.root_ignore import parse_ignore, stage_entries


@pytest.mark.parametrize("data", [b"", b"\n", b"\n"*10000, b"x"*IGNORE_BYTES,
    codecs.BOM_UTF8+b"# hi\r\nx  \r\n!x", b"#\n!one\n\\!literal\n", "А\u2029⟦".encode()])
def test_lossless_roundtrip(data):
    doc = IgnoreText.parse(data)
    assert doc.encode(doc.text) == data


@pytest.mark.parametrize("data", [b"\0", b"\xff", b"x\r", b"a\r\nb\n", b"\n"*10001, b"x"*(IGNORE_BYTES+1)])
def test_invalid_input_and_edit(data):
    with pytest.raises(ProtectedFileError):
        IgnoreText.parse(data)
    if data.isascii():
        with pytest.raises(ProtectedFileError):
            IgnoreText.parse(b"").encode(data.decode())


@pytest.mark.parametrize("rc,raw", [(1,b"junk"),(0,b""),(0,b"a\0"+b"1\0p\0path"),(0,b"a\0x\0p\0path\0"),
    (0,b"a\0"+b"1\0p\0another\0"),(0,b"a\0"+b"1\0p\0path\0extra\0"),(128,b"")])
def test_bad_native_result(rc, raw):
    with pytest.raises(ProtectedFileError):
        parse_ignore(rc, raw, b"path")


def test_native_rule_and_stage_framing():
    assert parse_ignore(1,b"",b"x").kind == "none"
    for pattern, kind in [(b"!x","included"), (b"\\!x","ignored"),(b"x","ignored")]:
        result = parse_ignore(0,b".gitignore\0"+b"12\0"+pattern+b"\0x\0",b"x")
        assert (result.kind,result.line,result.pattern)==(kind,12,pattern.decode())
    row = b"100644 "+b"0"*40+b" 0\tx\0"
    assert stage_entries(row,b"x") == ((b"100644",0),)
    for broken in (row[:-1], row+row, row.replace(b"\tx",b"\ty"), row.replace(b" 0\t",b" x\t")):
        with pytest.raises(ProtectedFileError):
            stage_entries(broken,b"x")


@pytest.mark.skipif(os.name != "nt",reason="native Windows publish")
@pytest.mark.parametrize("race",["clean","preflight","publish"])
def test_create_complete_never_replace(tmp_path, monkeypatch, race):
    path = tmp_path/".gitignore"
    parents, missing = fs.optional_file(path,limit=IGNORE_BYTES)
    assert missing is None
    original = fs._publish
    def racing(k, h, target):
        if race == "publish":
            target.write_bytes(b"competitor")
        original(k,h,target)
    monkeypatch.setattr(fs,"_publish",racing)
    def validate():
        if race=="preflight":
            path.write_bytes(b"competitor")
    if race=="clean":
        evidence=fs.create_file(path,parents,b"new",validate)
        assert evidence==fs.read_file(path) and evidence.data==b"new"
    else:
        with pytest.raises((ProtectedFileError,OSError)):
            fs.create_file(path,parents,b"draft",validate)
        assert path.read_bytes()==b"competitor"
    assert list(tmp_path.iterdir())==[path]


@pytest.mark.skipif(os.name != "nt",reason="Windows ACL and identity")
@pytest.mark.parametrize("change",["acl","identity","hardlink","parent"])
def test_preserve_competitor_and_links(tmp_path,change):
    base=tmp_path/"work";base.mkdir()
    path=base/".gitignore";path.write_bytes(b"original")
    proof=fs.read_file(path)
    def late():
        if change=="acl":
            subprocess.run(["icacls",str(path),"/inheritance:d"],check=True,capture_output=True)
        if change=="identity":
            path.rename(base/"previous");path.write_bytes(b"original")
        if change=="hardlink":
            os.link(path,base/"alias")
    if change=="parent":
        base.rename(tmp_path/"former");base.mkdir();path.write_bytes(b"original")
    with pytest.raises((ProtectedFileError,OSError)):
        fs.write_file(path,proof,b"draft",late)
    assert path.read_bytes()==b"original" and not list(base.glob(".gv-*"))


@pytest.mark.skipif(os.name != "nt",reason="native Windows junction")
def test_reparse_ancestor_is_never_followed(tmp_path):
    import _winapi
    outside = tmp_path/"data"
    outside.mkdir()
    (outside/".gitignore").write_bytes(b"untouched")
    alias = tmp_path/"junction"
    _winapi.CreateJunction(str(outside), str(alias))
    with pytest.raises(ProtectedFileError, match="reparse"):
        fs.optional_file(alias/".gitignore", limit=IGNORE_BYTES)
    assert (outside/".gitignore").read_bytes() == b"untouched"


def test_cancelled_and_consumed_file_permits_cannot_be_reused():
    from git_visualizer.presentation.controllers.ignore_flow import IgnorePermit
    permit = IgnorePermit()
    permit.claim()
    with pytest.raises(ValueError):
        permit.claim()
    permit.clear()
    assert not permit.is_set()
    cancelled = IgnorePermit()
    cancelled.clear()
    with pytest.raises(ValueError):
        cancelled.claim()
