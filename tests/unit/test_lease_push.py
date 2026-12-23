import pytest
from git_visualizer.domain.models.lease import LeasePushOutcome as Outcome
from git_visualizer.infrastructure.git.lease_push import parse_outcome,push_arguments,_check_mapping
from git_visualizer.infrastructure.git.git_errors import GitOutputParseError


A,B="a"*40,"b"*40
PAIR=A+":refs/heads/main"


def test_exact_lease_argv():
    assert push_arguments("origin","main",A,B)==["-c","push.followTags=false","push","--porcelain",
        "--recurse-submodules=no","--force-with-lease=refs/heads/main:"+B,"origin",PAIR]


@pytest.mark.parametrize("args",[("-f","main",A,B),(".","main",A,B),("o","../main",A,B),
    ("o","ref\0",A,B),("o","main","HEAD",B),("o","main",A,"")])
def test_bad_input_never_builds_command(args):
    with pytest.raises(ValueError):
        push_arguments(*args)


@pytest.mark.parametrize("flag,want",[(" ",Outcome.UPDATED),("+",Outcome.UPDATED),("=",Outcome.UP_TO_DATE)])
def test_exact_status(flag,want):
    assert parse_outcome(f"To local\n{flag}\t{PAIR}\ttext\nDone\n",A,"main") is want


@pytest.mark.parametrize("body",["", "Done", f"*\t{PAIR}\tnew",f"!\t{PAIR}\trejected",
    f"=\t{PAIR}2\tup to date", f"+\t{PAIR}\tx\n=\t{PAIR}\ty", f"+ {PAIR}\ttext",
    f"+\t{PAIR}\ttext\nmalformed", f"+\t{PAIR}\t"])
def test_malformed_or_ambiguous_never_claims_update(body):
    with pytest.raises(GitOutputParseError):
        parse_outcome(body,A,"main")


@pytest.mark.parametrize("rows",[
    ("remote.origin.fetch\n+refs/heads/*:refs/remotes/origin/*","remote.peer.fetch\n+refs/heads/*:refs/remotes/origin/*"),
    ("remote.origin.fetch\n+refs/heads/*:refs/remotes/origin/*","remote.origin.fetch\n^refs/heads/main"),
    ("remote.origin.fetch\n+refs/heads/main:refs/remotes/origin/other",),
    ("remote.origin.fetch\n+refs/heads/other:refs/remotes/origin/main",)])
def test_ambiguous_mapping_refused(rows):
    with pytest.raises(ValueError):
        _check_mapping(rows,"origin","refs/heads/main","refs/remotes/origin/main")
