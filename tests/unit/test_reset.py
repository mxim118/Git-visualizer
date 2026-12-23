import pytest

from git_visualizer.domain.models.reset import ResetMode
from git_visualizer.infrastructure.git.reset import records, reset_arguments
from git_visualizer.application.services.commit_service import CommitService


@pytest.mark.parametrize("mode", list(ResetMode))
def test_exact_argv(mode):
    oid = "a"*40
    assert reset_arguments(oid, mode) == ["-c", "submodule.recurse=false", "reset", "--"+mode.value, oid, "--"]


@pytest.mark.parametrize("oid,mode", [("a"*7,ResetMode.HARD),("-"*40,ResetMode.SOFT),("a"*40,"hard")])
def test_bad_input_before_git(oid, mode):
    with pytest.raises(ValueError):
        CommitService(lambda _: pytest.fail("Git called")).prepare_reset(None, oid, mode)


@pytest.mark.parametrize("raw", ["bad", "100644 bad 0\tx\0", "100644 "+"a"*40+" 2\tx\0",
    "100644 "+"a"*40+" 0\t../x\0", "100644 "+"a"*40+" 0\tfoo/.git/x\0",
    "100644 "+"a"*40+" 0\t\ufffd\0"])
def test_malformed_scope_refused(raw):
    with pytest.raises(ValueError):
        records(raw, index=True)


def test_literal_path():
    path = "-каталог/[ab]\t\n"
    assert records("100644 "+"a"*40+" 0\t"+path+"\0", index=True)[path] == ("100644", "a"*40)
