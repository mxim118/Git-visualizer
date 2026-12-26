"""FR-GIT-04: only safe records through the common invocation lifecycle."""
import subprocess
from dataclasses import fields
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor

import pytest
from git_visualizer.domain.models.git_journal import (
    GitCommandContext, GitCommandJournal, GitCommandOutcome, GitCommandSource,
    GitScopeId, GitJournalEntry, git_command_context, JOURNAL_CAPACITY,
)
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError, GitLaunchError, GitNotFoundError, GitReadLimitError, GitTimeoutError,
)
from git_visualizer.infrastructure.git.safe_operation import safe_git_operation


@pytest.mark.parametrize("argv, kind, expected", [
    (["-c","http.extraHeader=SECRET","--no-pager","fetch","--refmap=SECRET","https://u:SECRET@test/repo"], "fetch", "git <…> --no-pager fetch --refmap=<…> <…>"),
    (["commit","-m","--force","--","SECRET-file"],"commit","git commit -m <…> -- <…>"),
    (["diff","--cached","--","--force","SECRET"],"diff","git diff --cached -- <…> <…>"),
    (["log","--grep=SECRET","--max-count","3"],"log","git log --grep=<…> --max-count <…>"),
    (["stash","list","--format=SECRET"],"stash","git stash list --format=<…>"),
    (["rebase","--skip"],"rebase","git rebase --skip"),
    (["--version"],"version","git --version"),
    (["SECRET-executable","--cached"],"unknown","Git-команда"),
    (["status","--SECRET=arg"],"unknown","Git-команда"),
    (["--SECRET-option","status"],"unknown","Git-команда"),
])
def test_allowlisted_operation_never_retains_args(argv,kind,expected):
    op=safe_git_operation(argv)
    assert op.type_name == kind and op.display == expected
    assert "SECRET" not in repr(op)


def fake_process(*, returncode=0, stdout=b"", stderr=b"", error=None):
    def execute(command,**kwargs):
        if error is not None:
            raise error
        return subprocess.CompletedProcess(command,returncode,stdout=stdout,stderr=stderr)
    return execute


@pytest.mark.parametrize("mode, outcome, code, error_type", [
    ("success",GitCommandOutcome.EXIT,0,None),
    ("unchecked",GitCommandOutcome.EXIT,17,None),
    ("checked",GitCommandOutcome.EXIT,17,GitCommandError),
    ("bytes",GitCommandOutcome.EXIT,0,None),
    ("bytes_checked",GitCommandOutcome.EXIT,17,GitCommandError),
    ("bytes_unchecked",GitCommandOutcome.EXIT,17,None),
    ("timeout",GitCommandOutcome.TIMEOUT,None,GitTimeoutError),
    ("bounded_timeout",GitCommandOutcome.TIMEOUT,None,GitTimeoutError),
    ("notfound",GitCommandOutcome.NOT_STARTED,None,GitNotFoundError),
    ("launch",GitCommandOutcome.NOT_STARTED,None,GitLaunchError),
    ("cwd",GitCommandOutcome.NOT_STARTED,None,GitLaunchError),
    ("limit_result",GitCommandOutcome.OUTPUT_LIMIT,None,GitReadLimitError),
    ("limit_stream",GitCommandOutcome.OUTPUT_LIMIT,None,GitReadLimitError),
    ("invalid_limit",GitCommandOutcome.NOT_STARTED,None,ValueError),
    ("invalid_arguments",GitCommandOutcome.NOT_STARTED,None,TypeError),
])
def test_single_safe_record_per_invocation(mode,outcome,code,error_type,tmp_path,monkeypatch):
    secret="UNIQUE_JOURNAL_SECRET_8221"
    monkeypatch.setenv("SYNTHETIC_GIT_SECRET",secret)
    raw=secret.encode()+b"\x00\xff"
    fake_error=None
    if mode in ("timeout","bounded_timeout"):
        fake_error=subprocess.TimeoutExpired(secret,1,output=raw,stderr=raw)
    elif mode=="notfound":
        fake_error=FileNotFoundError(secret)
    elif mode=="launch":
        fake_error=OSError(secret)
    elif mode=="limit_stream":
        fake_error=GitReadLimitError(5,"bytes",command=[secret])
    runner=GitRunner(process_runner=fake_process(
        returncode=17 if mode in ("checked","unchecked","bytes_checked","bytes_unchecked") else 0,
        stdout=raw,stderr=raw,error=fake_error))
    args=["-c","http.extraHeader="+secret,"log","--grep="+secret,secret]
    cwd=tmp_path / secret if mode=="cwd" else tmp_path
    context=GitCommandContext(GitCommandSource.BACKGROUND,GitScopeId(2,7,9),"Visible Repo")
    def invoke():
        if mode in ("bytes","bytes_checked","bytes_unchecked","bounded_timeout","limit_result","limit_stream","invalid_limit"):
            return runner.run_bytes(args,cwd=cwd,check=mode!="bytes_unchecked",
                                    max_bytes=(2 if mode=="limit_result" else -1 if mode=="invalid_limit" else 1024),
                                    stdin_data=raw)
        return runner.run(secret if mode=="invalid_arguments" else args,cwd=cwd,
                          check=mode!="unchecked",stdin_data=raw)
    with git_command_context(context):
        if error_type:
            with pytest.raises(error_type):
                invoke()
        else:
            result=invoke()
            assert result.returncode==code
            if mode=="bytes":
                assert result.stdout==raw
    revision,rows=runner.journal.snapshot()
    assert revision==1 and len(rows)==1
    entry=rows[0]
    assert entry.outcome is outcome and entry.exit_code==code
    assert entry.context==context and entry.duration_ms>=0
    assert secret not in repr(entry) and "http.extraHeader" not in repr(entry)
    assert {field.name for field in fields(entry)}=={"completed_at","duration_ms","context","operation","outcome","exit_code","error_kind"}


def test_observer_failure_does_not_change_success_or_error(monkeypatch):
    runner=GitRunner(process_runner=fake_process(stdout=b"actual"))
    monkeypatch.setattr(runner.journal,"append",lambda _row: (_ for _ in ()).throw(RuntimeError("secret observer")))
    assert runner.run(["status"]).stdout=="actual"
    failing=GitRunner(process_runner=fake_process(returncode=22,stderr=b"actual error"),journal=runner.journal)
    with pytest.raises(GitCommandError) as error:
        failing.run(["status"])
    assert error.value.returncode==22 and error.value.stderr=="actual error"


def test_ring_keeps_latest_500_clear_is_memory_only():
    journal=GitCommandJournal()
    for i in range(JOURNAL_CAPACITY+12):
        journal.append(GitJournalEntry(datetime.now(timezone.utc),i,GitCommandContext(),
                                       safe_git_operation(["status"]),GitCommandOutcome.EXIT,0,None))
    revision,rows=journal.snapshot()
    assert journal.snapshot_after(revision) is None
    assert journal.snapshot_after(revision - 1) == (revision, rows)
    assert revision==512 and len(rows)==500
    assert rows[0].duration_ms==511 and rows[-1].duration_ms==12
    journal.clear()
    assert journal.snapshot()==(513,())
    assert journal.snapshot_after(revision) == (513, ())
    assert journal.snapshot_after(513) is None


def test_threaded_contexts_and_ring_are_isolated():
    runner=GitRunner(process_runner=fake_process())
    def work(i):
        context=GitCommandContext(GitCommandSource.BACKGROUND if i%2 else GitCommandSource.MANUAL,
                                  GitScopeId(1,i,i+1),"Task Repo")
        with git_command_context(context):
            runner.run(["status"])
        runner.run(["--version"])
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(work,range(40)))
    _,rows=runner.journal.snapshot()
    assert len(rows)==80
    scoped=[row for row in rows if row.context.scope is not None]
    assert len(scoped)==40 and {x.context.scope.generation for x in scoped}==set(range(40))
    assert all(x.context.source is (GitCommandSource.BACKGROUND if x.context.scope.generation%2 else GitCommandSource.MANUAL) for x in scoped)
    assert all(x.context.repository_name is None for x in rows if x.context.scope is None)


@pytest.mark.parametrize("name",["C:/private/SECRET","https://user:SECRET@host/repo","private\\SECRET","secret\nSECRET"])
def test_repository_display_name_never_contains_path_or_url(name):
    context=GitCommandContext(repository_name=name)
    assert context.repository_name=="Репозиторий"
    assert "SECRET" not in repr(context)


def test_real_process_timeout_and_bounded_output_are_one_record_each():
    import sys
    runner=GitRunner(git_executable=sys.executable)
    with pytest.raises(GitTimeoutError):
        runner.run(["-c","import time; time.sleep(4)"],timeout=.1)
    with pytest.raises(GitReadLimitError):
        runner.run_bytes(["-c","print('UNIQUE_SECRET_REAL_BYTE_LIMIT' * 10000)"],
                         max_bytes=100,timeout=10)
    _,rows=runner.journal.snapshot()
    assert [r.outcome for r in rows]==[GitCommandOutcome.OUTPUT_LIMIT,GitCommandOutcome.TIMEOUT]
    assert "UNIQUE_SECRET_REAL_BYTE_LIMIT" not in repr(rows)


def test_scoped_worker_captures_owner_generation_and_source_before_start(qt_app):
    from PySide6.QtTest import QTest
    from git_visualizer.presentation.workers.task_runner import TaskRunner
    pool=TaskRunner(max_thread_count=1)
    scope=pool.scope()
    runner=GitRunner(process_runner=fake_process())
    scope.generation=3
    scope.set_journal_repository("Old View")
    first=scope.submit(lambda:runner.run(["status"]),name="fixture",journal_source=GitCommandSource.BACKGROUND)
    scope.generation=4
    scope.set_journal_repository("New View")
    second=scope.submit(lambda:runner.run(["status"]),name="fixture2",journal_source=GitCommandSource.MANUAL)
    assert first is not None and second is not None
    for _ in range(500):
        qt_app.processEvents()
        if not pool.active_tasks():
            break
        QTest.qWait(10)
    assert not pool.active_tasks()
    _,rows=runner.journal.snapshot()
    assert len(rows)==2
    assert {(r.context.scope.generation,r.context.repository_name,r.context.source) for r in rows}=={
        (3,"Old View",GitCommandSource.BACKGROUND),(4,"New View",GitCommandSource.MANUAL)}


def test_check_false_diagnostic_classifier_failure_preserves_exit(monkeypatch):
    from git_visualizer.infrastructure.git import git_runner
    def fail(*args, **kwargs):
        raise RuntimeError("unavailable diagnostic classifier")
    monkeypatch.setattr(git_runner,"classify_command_error",fail)
    runner=GitRunner(process_runner=fake_process(returncode=3,stderr=b"actual"))
    result=runner.run(["status"],check=False)
    assert result.returncode==3 and result.stderr=="actual"
    _,rows=runner.journal.snapshot()
    assert len(rows)==1 and rows[0].exit_code==3 and rows[0].error_kind=="unknown"
