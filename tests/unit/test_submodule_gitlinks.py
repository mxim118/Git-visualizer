from git_visualizer.domain.models.submodule import SubmoduleRefusal
from git_visualizer.infrastructure.git.git_errors import GitLocalReadUnavailable
from git_visualizer.infrastructure.git.submodules import parse_gitlinks, parse_mapping
import pytest

A, B, C = [b"a"*40, b"b"*40, b"c"*40]


def test_nul_records_stage0_and_unmerged_and_removal():
    idx = (b"160000 "+B+b" 0\tpath [a]\x00"
           b"160000 "+A+b" 2\tconflict\x00"
           b"160000 "+C+b" 3\tconflict\x00")
    tree = (b"160000 commit "+A+b"\tpath [a]\x00"
            b"160000 commit "+A+b"\tremoved\x00")
    rows = {r.path:r for r in parse_gitlinks(idx,tree,{b"path [a]":"name"})}
    assert rows["path [a]"].index_oid == B.decode() and rows["path [a]"].head_oid == A.decode()
    assert rows["path [a]"].name == "name"
    assert rows["conflict"].unmerged and rows["conflict"].index_oid is None
    assert rows["removed"].head_oid == A.decode() and rows["removed"].index_oid is None


def test_framing_windows_unsafe_and_case_alias():
    paths = (b"a\tb", b"dir/a", b"DIR/b", b"\xff", b"../x")
    rows = parse_gitlinks(b"".join(b"160000 "+A+b" 0\t"+p+b"\x00" for p in paths), b"", {})
    assert {r.raw_path for r in rows} == set(paths)
    assert not any(r.addressable for r in rows)
    with pytest.raises(GitLocalReadUnavailable):
        parse_gitlinks(b"160000 "+A+b" 0\tx", b"", {})
    with pytest.raises(SubmoduleRefusal):
        parse_gitlinks(b"160000 "+A+b" 0\tx\0"+"160000 ".encode()+B+b" 0\tx\0", b"", {})


def test_mapping_only_path_no_url_and_duplicate():
    assert parse_mapping(b"submodule.module.name.path\nfoo bar\0") == {b"foo bar":"module.name"}
    with pytest.raises(SubmoduleRefusal):
        parse_mapping(b"submodule.a.path\nx\0submodule.b.path\nx\0")
    with pytest.raises(SubmoduleRefusal):
        parse_mapping(b"submodule.a.url\nnever-store\0")


def test_gitlink_count_limit():
    raw = b"".join(b"160000 "+A+b" 0\tmod-"+str(i).encode()+b"\0" for i in range(2001))
    with pytest.raises(SubmoduleRefusal):
        parse_gitlinks(raw,b"",{})
