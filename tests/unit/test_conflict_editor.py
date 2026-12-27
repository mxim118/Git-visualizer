import codecs
import os
import subprocess

import pytest

from git_visualizer.domain.models.conflict_editor import BYTE_LIMIT, ConflictEditorError, ConflictText, contains_markers
from git_visualizer.infrastructure.git.conflict_editor import stage_oids
from git_visualizer.infrastructure.git import protected_file as fs


@pytest.mark.parametrize("data", [b"", b"x", b"x\n", b"\n\n", codecs.BOM_UTF8+b"x\r\n", b"\n"*20000,
                                   b"x"*BYTE_LIMIT, "A\u00a0Б\u2028!".encode()])
def test_text_round_trip(data):
    t = ConflictText.parse(data)
    assert t.encode(t.text) == data


@pytest.mark.parametrize("data", [b"\xff", b"\x00", b"a\rb", b"a\r\nb\n", b"x"*(BYTE_LIMIT+1), b"a\n"*20001])
def test_text_refusals(data):
    with pytest.raises(ConflictEditorError):
        ConflictText.parse(data)


def test_literal_stages_and_marker_lines():
    h = b"a"*40
    path = "tab\tpath"
    rows = [b"100644 "+h+b" "+n+b"\t"+path.encode()+b"\0" for n in (b"3",b"1",b"2")]
    assert len(stage_oids(b"".join(rows), path)) == 3
    for raw in (b"",rows[0],rows[1]+rows[1],b"".join(rows).replace(b"100644", b"120000", 1),
                b"".join(rows).replace(b"100644",b"100755",1)):
        with pytest.raises(ConflictEditorError):
            stage_oids(raw,path)
    assert contains_markers("a\n<<<<<<< HEAD\nb")
    assert not contains_markers("a<<<<<<< HEAD")


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement contract")
@pytest.mark.parametrize("protected", [False, True])
def test_native_replace_preserves_dacl(tmp_path, protected):
    f = tmp_path/"target.txt"; f.write_bytes(b"old")
    if protected:
        subprocess.run(["icacls", str(f), "/inheritance:d"], check=True, capture_output=True)
    old = fs.read_file(f)
    new = fs.write_file(f, old, b"new", lambda: None)
    assert old.acl == new.acl and new.data == b"new" and old.identity != new.identity
    assert list(tmp_path.iterdir()) == [f]


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement contract")
def test_hidden_attribute_survives_replace(tmp_path):
    import ctypes
    from ctypes import wintypes as w
    f=tmp_path/"hidden.txt"; f.write_bytes(b"old")
    k=ctypes.WinDLL("kernel32",use_last_error=True)
    k.SetFileAttributesW.argtypes=[w.LPCWSTR,w.DWORD]
    assert k.SetFileAttributesW(str(f),2)
    original=fs.read_file(f)
    new=fs.write_file(f,original,b"new",lambda:None)
    assert new.mode==original.mode and new.mode[0] & 2 and f.read_bytes()==b"new"


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement contract")
def test_late_external_write_after_staging_preserved(tmp_path):
    f=tmp_path/"late.txt"; f.write_bytes(b"old")
    original=fs.read_file(f)
    with pytest.raises(ConflictEditorError,match="изменились"):
        fs.write_file(f,original,b"draft",lambda:f.write_bytes(b"outside"))
    assert f.read_bytes()==b"outside" and list(tmp_path.iterdir())==[f]


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement contract")
def test_real_windows_sharing_failure_never_unlinks_destination(tmp_path):
    import ctypes
    f=tmp_path/"shared.txt"; f.write_bytes(b"old")
    original=fs.read_file(f)
    k,_=fs._api()
    handle=k.CreateFileW(str(f),0x80000000,1,None,3,0,None)  # real reader, denies write/delete
    assert handle != ctypes.c_void_p(-1).value
    try:
        with pytest.raises(ConflictEditorError,match="Файл не изменён"):
            fs.write_file(f,original,b"new",lambda:None)
    finally:
        k.CloseHandle(handle)
    assert fs.read_file(f)==original and list(tmp_path.iterdir())==[f]


@pytest.mark.skipif(os.name != "nt", reason="Windows replacement contract")
@pytest.mark.parametrize("outcome", ["before","original_only","original_in_backup","third_party"])
def test_failed_replace_preserves_only_copy_and_external_edit(tmp_path, monkeypatch, outcome):
    f = tmp_path/"target.txt"; f.write_bytes(b"old")
    orig = fs.read_file(f)
    def replace(k, path, temp, backup):
        if outcome != "original_only":
            path.rename(backup)
            if outcome == "third_party":
                path.write_bytes(b"external")
        raise OSError("test I/O failure")
    monkeypatch.setattr(fs,"_replace",replace)
    def late():
        if outcome == "before":
            raise ConflictEditorError("state changed")
    with pytest.raises(ConflictEditorError) as err:
        fs.write_file(f, orig, b"new", late)
    if outcome in {"before","original_only"}:
        assert list(tmp_path.iterdir()) == [f] and f.read_bytes() == b"old"
    else:
        assert next(tmp_path.glob("*.bak")).read_bytes() == b"old"
        assert next(tmp_path.glob("*.tmp")).read_bytes() == b"new"
        assert (not f.exists()) if outcome == "original_in_backup" else f.read_bytes()==b"external"
        assert ".bak" in str(err.value)
