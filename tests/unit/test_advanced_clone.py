from pathlib import Path
import pytest
from git_visualizer.domain.models.clone import CloneOptions, CloneScope, CloneRefusal, validate_options
from git_visualizer.infrastructure.git.advanced_clone import _attributes, _depth_proof, _tree, args_for_clone

@pytest.mark.parametrize("opts",[
    CloneOptions(depth=0), CloneOptions(depth=10001), CloneOptions(depth=True),
    CloneOptions(branch="-bad"), CloneOptions(branch="HEAD"), CloneOptions(branch="@{-1}"),
    CloneOptions(branch="refs/tags/foo"), CloneOptions(branch="foo..bar"),
])
def test_bad_options(opts):
    with pytest.raises(CloneRefusal):
        validate_options(opts)

def test_exact_advanced_argv():
    assert args_for_clone("origin",Path("target"),CloneOptions(branch="topic",depth=2,scope=CloneScope.ALL), local=True)==[
        "clone","--progress","--branch","topic","--depth","2","--no-single-branch","--no-local",
        "--no-checkout","--template=","--no-recurse-submodules","--","origin","target"]
    assert args_for_clone("https://example.test/x",Path("target"),CloneOptions(scope=CloneScope.SINGLE), local=False)==[
        "clone","--progress","--single-branch","--no-checkout","--template=","--no-recurse-submodules","--",
        "https://example.test/x","target"]
    assert not CloneOptions().advanced

@pytest.mark.parametrize("raw",[
    b"*.bin filter=evil\n", b"*.bin working-tree-encoding=UTF-16\n",
    b"*.bin FILTER=LFS\n", b"*.bin fi\\\\lter=evil\n", b"*.bin filter=lfs\\0\n",
])
def test_unverified_attrs_refuse(raw):
    with pytest.raises(CloneRefusal):
        _attributes(raw)

def test_attributes_and_case_collisions():
    assert _attributes(b"*.bin filter=lfs diff=lfs merge=lfs -text\r\n")
    assert _attributes(b'"a b.bin" filter=lfs\n')
    assert not _attributes(b"# comment\n*.txt text eol=lf\n")
    oid=b"a"*40
    with pytest.raises(CloneRefusal):
        _tree(b"100644 blob "+oid+b"\tFile\x00100644 blob "+oid+b"\tfile\x00")

def test_nonlinear_depth():
    a,b,c,d=(x*40 for x in "abcd")
    _depth_proof(f"{a} {b} {c}\n{b} {d}\n{c} {d}\n{d}\n".encode(),[a],{d},3)
    with pytest.raises(CloneRefusal,match="clone_depth"):
        _depth_proof(f"{a} {b} {c}\n{b} {d}\n{c} {d}\n{d}\n".encode(),[a],set(),2)
    _depth_proof(f"{a} {b} {c}\n{b}\n{c}\n".encode(),[a],set(),2)
