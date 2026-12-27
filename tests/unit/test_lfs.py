import hashlib
import os

import pytest

from git_visualizer.domain.models.lfs import parse_pointer, PAYLOAD_LIMIT
from git_visualizer.domain.models.worktree_file import ProtectedFileError
from git_visualizer.infrastructure.git.lfs import (
    Deadline, _batch_blobs, _batch_sizes, parse_attrs, parse_index,
)
from git_visualizer.infrastructure.git import protected_file as fs


def pointer(data):
    return b"version https://git-lfs.github.com/spec/v1\noid sha256:"+hashlib.sha256(data).hexdigest().encode()+b"\nsize "+str(len(data)).encode()+b"\n"


@pytest.mark.parametrize("data",[b"",b"hello",b"x"*50000])
def test_pointer(data):
    p=parse_pointer(pointer(data))
    assert p.oid==hashlib.sha256(data).hexdigest() and p.size==len(data)


@pytest.mark.parametrize("suffix",[b"extension x\n",b"\0",b" ",b"1",b"\r\n"])
def test_noncanonical_pointer(suffix):
    with pytest.raises(ProtectedFileError):
        parse_pointer(pointer(b"x")+suffix)


def test_native_framing():
    oid=b"a"*40
    path=b"a[b].bin"
    assert parse_index(b"100644 "+oid+b" 0\t"+path+b"\0")=={path:[(b"100644",oid,0)]}
    assert parse_attrs(path+b"\0filter\0lfs\0",[path])==[path]
    assert _batch_sizes(oid+b" blob 3\n",[oid])=={oid:3}
    assert _batch_blobs(oid+b" blob 3\nabc\n",{oid:3})=={oid:b"abc"}
    for f in (lambda:parse_attrs(b"other\0filter\0lfs\0",[path]),
              lambda:parse_index(b"100644 "+oid+b" 0\tx"),
              lambda:_batch_blobs(oid+b" blob 3\nabc",{oid:3}),
              lambda:_batch_sizes(oid+b" tree 1\n",[oid])):
        with pytest.raises(ProtectedFileError): f()


@pytest.mark.skipif(os.name!="nt",reason="native Windows streaming")
@pytest.mark.parametrize("case",["success","digest","oversize","stale","cancel","timeout","late_git_error"])
def test_stream(tmp_path,case):
    p=tmp_path/"pointer";p.write_bytes(b"old")
    f=tmp_path/"object";data=b"q"*(2*1024*1024+1);f.write_bytes(data)
    original=fs.read_file(p);cache=fs.stream_header(f)
    deadline=Deadline()
    def late():
        if case=="stale":p.write_bytes(b"outside")
        if case=="cancel":deadline.live=lambda:False
        if case=="timeout":deadline.end=0
        if case=="late_git_error":
            from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
            raise GitLocalReadUnavailable("Test local reader failure.")
    def call():
        return fs.replace_from_stream(p,original,f,cache,size=len(data),
            digest=("0"*64 if case=="digest" else hashlib.sha256(data).hexdigest()),
            limit=(len(data)-1 if case=="oversize" else PAYLOAD_LIMIT),check=deadline.check,
            validate=late,authorize=deadline.claim)
    if case=="success":
        result=call()
        assert result.size==len(data) and result.acl==original.acl and p.read_bytes()==data
    else:
        from git_visualizer.infrastructure.git.git_errors import GitError
        with pytest.raises((ProtectedFileError,GitError)): call()
        assert p.read_bytes()==(b"outside" if case=="stale" else b"old")
    assert f.read_bytes()==data
    assert not list(tmp_path.glob(".gv-*"))


@pytest.mark.skipif(os.name!="nt",reason="native Windows size guard")
def test_one_byte_above_limit_refused_before_read(tmp_path):
    p=tmp_path/"pointer";p.write_bytes(b"old")
    f=tmp_path/"too_big"
    with f.open("wb") as stream:
        stream.truncate(PAYLOAD_LIMIT+1)
    original=fs.read_file(p)
    with pytest.raises(ProtectedFileError,match="лимит"):
        fs.replace_from_stream(p,original,f,fs.stream_header(f),size=PAYLOAD_LIMIT+1,
            digest="0"*64,limit=PAYLOAD_LIMIT,check=lambda:pytest.fail("must not stream"),
            validate=lambda:None,authorize=lambda:None)
    assert p.read_bytes()==b"old" and not list(tmp_path.glob(".gv-*"))


def test_unc_refused_without_opening_it():
    from pathlib import PureWindowsPath
    from git_visualizer.infrastructure.git.lfs import _require_local_volume
    with pytest.raises(ProtectedFileError):
        _require_local_volume(PureWindowsPath(r"\\server\share\repo"))
