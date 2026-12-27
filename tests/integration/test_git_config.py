"""FR-GIT-05: real native config on disposable repos, both Git versions."""
import os
from pathlib import Path
from dataclasses import replace
from types import SimpleNamespace
import pytest

from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models.git_config import (
    ConfigKey, ConfigKind, ConfigPlan, ConfigRefusal, LogDate,
)
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner

D, L = ConfigKey.DIFF_CONTEXT, ConfigKey.LOG_DATE


class RecordingRunner(GitRunner):
    def __init__(self):
        super().__init__()
        self.calls = []
    def run_bytes(self, args, **kwargs):
        self.calls.append((tuple(args), kwargs.get("read_only", True), kwargs.get("cwd")))
        return super().run_bytes(args, **kwargs)


def context(root, runner=None):
    runner = runner or RecordingRunner()
    svc = RepositoryService(lambda p: GitRepository(runner, p))
    location = GitRepository(runner, root).get_repository_location()
    return svc, location, runner


def configure_global(git, root, monkeypatch):
    home = Path(os.environ["HOME"])
    home.mkdir(parents=True, exist_ok=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", str(home/".gitconfig"))
    git(root, "config", "--global", "diff.context", "6")
    git(root, "config", "--global", "log.date", "relative")


def plan(snapshot, key, value):
    return ConfigPlan(snapshot=snapshot, key=key, value=value)


def apply(svc, loc, snapshot, key, value, claim=lambda: None):
    return svc.apply_local_config(loc, plan(snapshot,key,value), pre_write_check=claim)


def writer_calls(runner):
    return [args for args, read, _ in runner.calls if not read]


def test_common_local_add_change_unset_and_privacy(make_repo, git, monkeypatch):
    root = make_repo()
    configure_global(git, root, monkeypatch)
    git(root, "config", "--local", "alias.synthetic", "SYNTHETIC-UNRELATED-PRIVATE")
    before_head = (root/".git/HEAD").read_bytes()
    before_index = (root/".git/index").read_bytes()
    svc, loc, runner = context(root)
    snap = svc.read_allowed_config(loc)
    assert snap.row(D).local.kind is ConfigKind.ABSENT and snap.row(D).effective.value == 6
    assert snap.row(L).effective.value is LogDate.RELATIVE
    added = apply(svc,loc,snap,D,8)
    assert added.verified, added
    assert added.snapshot.row(D).local.value == 8 and added.snapshot.row(D).effective.value == 8
    assert added.snapshot.row(D).effective.count == 2
    same = apply(svc,loc,added.snapshot,D,8)
    assert same.verified and not same.writer_attempted
    changed = apply(svc,loc,same.snapshot,D,0)
    assert changed.verified and changed.snapshot.row(D).local.value == 0
    removed = apply(svc,loc,changed.snapshot,D,None)
    assert removed.verified and removed.snapshot.row(D).local.kind is ConfigKind.ABSENT
    assert removed.snapshot.row(D).effective.value == 6
    date = apply(svc,loc,removed.snapshot,L,LogDate.ISO_STRICT)
    assert date.verified and date.snapshot.row(L).effective.value is LogDate.ISO_STRICT
    assert (root/".git/HEAD").read_bytes()==before_head and (root/".git/index").read_bytes()==before_index
    assert git(root,"config","--local","--get","alias.synthetic").strip()=="SYNTHETIC-UNRELATED-PRIVATE"
    assert "SYNTHETIC-UNRELATED-PRIVATE" not in repr(date)
    writes = writer_calls(runner)
    assert writes == [
        ("config","--local","--no-includes","diff.context","8"),
        ("config","--local","--no-includes","diff.context","0"),
        ("config","--local","--no-includes","--unset","diff.context"),
        ("config","--local","--no-includes","log.date","iso-strict"),
    ]
    for argv, read, cwd in runner.calls:
        if argv[0]=="config":
            assert "--list" not in argv and "--show-origin" not in argv
            assert "diff.context" in argv or "log.date" in argv


def test_effective_include_and_other_scope_unchanged(make_repo, git, monkeypatch, tmp_path):
    root = make_repo()
    configure_global(git, root, monkeypatch)
    included = tmp_path / "synthetic-include.cfg"
    included.write_bytes(b"[diff]\n\tcontext = 12\n[log]\n\tdate = UNKNOWN-PRIVATE-DATE\n[credential]\n\thelper = SECRET-MARKER\n")
    git(root,"config","--local","diff.context","8")
    git(root,"config","--local","include.path",str(included))
    before = included.read_bytes()
    svc,loc,runner=context(root)
    snap=svc.read_allowed_config(loc)
    assert snap.row(D).local.value==8 and snap.row(D).effective.value==12 and snap.row(D).effective.count==3
    assert snap.row(L).local.kind is ConfigKind.ABSENT and snap.row(L).effective.kind is ConfigKind.UNSUPPORTED
    assert "UNKNOWN-PRIVATE-DATE" not in repr(snap) and "SECRET-MARKER" not in repr(snap) and str(included) not in repr(snap)
    result=apply(svc,loc,snap,D,9)
    assert result.verified and result.snapshot.row(D).local.value==9 and result.snapshot.row(D).effective.value==12
    assert included.read_bytes()==before
    assert not any("--show-origin" in argv or "--list" in argv or "credential.helper" in argv for argv,_,_ in runner.calls)


def test_linked_common_local_with_worktree_override(make_repo, git, tmp_path, monkeypatch):
    root=make_repo()
    configure_global(git, root, monkeypatch)
    git(root,"config","--local","diff.context","8")
    git(root,"branch","topic")
    linked=tmp_path/"linked config"
    git(root,"worktree","add","--",str(linked),"topic")
    git(root,"config","--local","extensions.worktreeConfig","true")
    git(linked,"config","--worktree","diff.context","12")
    child_config=Path(git(linked,"rev-parse","--absolute-git-dir").strip())/"config.worktree"
    private=child_config.read_bytes()
    root_head=git(root,"rev-parse","HEAD")
    linked_head=git(linked,"rev-parse","HEAD")
    service,loc,runner=context(linked)
    main_svc,main_loc,_=context(root)
    assert main_loc.common_dir == loc.common_dir and main_loc.worktree != loc.worktree
    snapshot=service.read_allowed_config(loc)
    assert snapshot.row(D).local.value==8 and snapshot.row(D).effective.value==12
    assert snapshot.row(D).effective.count==3
    result=apply(service,loc,snapshot,D,9)
    assert result.verified, result
    assert result.snapshot.row(D).local.value==9 and result.snapshot.row(D).effective.value==12
    assert main_svc.read_allowed_config(main_loc).row(D).effective.value==9
    assert child_config.read_bytes()==private
    assert git(root,"rev-parse","HEAD")==root_head and git(linked,"rev-parse","HEAD")==linked_head
    assert writer_calls(runner)==[("config","--local","--no-includes","diff.context","9")]


def test_duplicate_empty_unknown_and_forged_values_refused_before_write(make_repo,git):
    root=make_repo()
    git(root,"config","--local","--add","diff.context","8")
    git(root,"config","--local","--add","diff.context","9")
    git(root,"config","--local","log.date","")
    before=(root/".git/config").read_bytes()
    service,loc,runner=context(root)
    snap=service.read_allowed_config(loc)
    assert snap.row(D).local.kind is ConfigKind.DUPLICATE and not snap.row(D).editable
    assert snap.row(L).local.kind is ConfigKind.EMPTY and not snap.row(L).editable
    with pytest.raises(ConfigRefusal):
        apply(service,loc,snap,D,6)
    with pytest.raises(ConfigRefusal):
        apply(service,loc,snap,L,LogDate.ISO)
    with pytest.raises(ConfigRefusal):
        apply(service,loc,snap,"credential.helper","x")
    assert not writer_calls(runner) and (root/".git/config").read_bytes()==before


def test_stale_value_and_native_value_pattern_is_not_cas(make_repo,git):
    root=make_repo()
    git(root,"config","--local","diff.context","8")
    service,loc,runner=context(root)
    snap=service.read_allowed_config(loc)
    git(root,"config","--local","diff.context","9")
    before=(root/".git/config").read_bytes()
    refused=apply(service,loc,snap,D,5)
    assert not refused.verified and not refused.writer_attempted and refused.snapshot.row(D).local.value==9
    assert not writer_calls(runner) and (root/".git/config").read_bytes()==before
    # Native counterexample, expressly restricted to this disposable fixture.
    git(root,"config","--local","--no-includes","diff.context","5","^8$")
    assert git(root,"config","--local","--get-all","diff.context").splitlines()==["9","5"]
    assert service.read_allowed_config(loc).row(D).local.kind is ConfigKind.DUPLICATE


def test_lock_before_proof_and_native_lock_race(make_repo,git):
    root=make_repo()
    git(root,"config","--local","diff.context","8")
    service,loc,runner=context(root)
    snap=service.read_allowed_config(loc)
    before=(root/".git/config").read_bytes()
    lock=root/".git/config.lock"
    lock.write_bytes(b"OTHER-WRITER")
    refused=apply(service,loc,snap,D,9)
    assert not refused.verified and refused.snapshot.locked and not refused.writer_attempted
    assert not writer_calls(runner) and lock.read_bytes()==b"OTHER-WRITER"
    with pytest.raises(ConfigRefusal):
        apply(service,loc,refused.snapshot,D,9)
    lock.unlink()
    snap=service.read_allowed_config(loc)
    result=apply(service,loc,snap,D,9,claim=lambda:lock.write_bytes(b"LATE-LOCK"))
    assert not result.verified and result.writer_attempted and result.snapshot.locked
    assert "config.lock" in result.message and lock.read_bytes()==b"LATE-LOCK"
    assert (root/".git/config").read_bytes()==before and len(writer_calls(runner))==1


def test_external_config_file_replacement_stale_and_hardlink_refused(make_repo,git,tmp_path):
    root=make_repo()
    git(root,"config","--local","diff.context","8")
    service,loc,runner=context(root)
    snap=service.read_allowed_config(loc)
    config=root/".git/config"
    copy=tmp_path/"replacement"
    copy.write_bytes(config.read_bytes())
    os.replace(copy,config)
    result=apply(service,loc,snap,D,9)
    assert not result.verified and not result.writer_attempted
    assert not writer_calls(runner)
    alias=tmp_path/"hardlink"
    os.link(config,alias)
    with pytest.raises(ConfigRefusal):
        service.read_allowed_config(loc)


def test_ambiguous_postcheck_no_retry_or_rollback(make_repo,git):
    root=make_repo()
    git(root,"config","--local","diff.context","8")
    class ExternalAfterWrite(RecordingRunner):
        def run_bytes(self,args,**kwargs):
            result=super().run_bytes(args,**kwargs)
            if not kwargs.get("read_only", True):
                git(root,"config","--local","diff.context","12")
            return result
    service,loc,runner=context(root,ExternalAfterWrite())
    snap=service.read_allowed_config(loc)
    result=apply(service,loc,snap,D,9)
    assert not result.verified and result.writer_attempted
    assert result.snapshot.row(D).local.value==12
    assert git(root,"config","--local","--get-all","diff.context").splitlines()==["12"]
    assert len(writer_calls(runner))==1


def test_permission_failure_is_reported_without_raw_error(make_repo,git):
    root=make_repo()
    git(root,"config","--local","diff.context","8")
    class RefusedWriter(RecordingRunner):
        def run_bytes(self,args,**kwargs):
            if not kwargs.get("read_only",True):
                self.calls.append((tuple(args),False,kwargs.get("cwd")))
                return SimpleNamespace(returncode=255, stdout=b"", stderr="PRIVATE-path permission denied")
            return super().run_bytes(args,**kwargs)
    service,loc,runner=context(root,RefusedWriter())
    snap=service.read_allowed_config(loc)
    before=(root/".git/config").read_bytes()
    result=apply(service,loc,snap,D,9)
    assert not result.verified and result.writer_attempted and result.snapshot.row(D).local.value==8
    assert "PRIVATE-path" not in repr(result)
    assert (root/".git/config").read_bytes()==before and len(writer_calls(runner))==1



@pytest.mark.skipif(os.name!="nt",reason="Native Win32 sharing/rename refusal")
def test_native_config_sharing_failure_preserves_file(make_repo,git):
    import ctypes
    from ctypes import wintypes
    root=make_repo()
    git(root,"config","--local","diff.context","8")
    svc,loc,runner=context(root)
    config=root/".git/config"
    snap=svc.read_allowed_config(loc)
    before=config.read_bytes()
    kernel=ctypes.WinDLL("kernel32",use_last_error=True)
    create=kernel.CreateFileW
    create.argtypes=(wintypes.LPCWSTR,wintypes.DWORD,wintypes.DWORD,ctypes.c_void_p,
                     wintypes.DWORD,wintypes.DWORD,wintypes.HANDLE)
    create.restype=wintypes.HANDLE
    close=kernel.CloseHandle
    close.argtypes=(wintypes.HANDLE,)
    close.restype=wintypes.BOOL
    handle=create(str(config),0x80000000,1,None,3,0,None)
    assert handle not in (None,ctypes.c_void_p(-1).value)
    try:
        result=apply(svc,loc,snap,D,9)
        assert not result.verified and result.writer_attempted, result
        assert config.read_bytes()==before
        assert len(writer_calls(runner))==1
    finally:
        assert close(handle)
