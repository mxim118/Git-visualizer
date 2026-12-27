"""Real, strictly local two-phase advanced clone on either Git version."""
from pathlib import Path
from time import monotonic
from threading import Event
import hashlib
import os
import pytest
from git_visualizer.application.errors import CloneValidationError, RepositoryCloneError
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models.clone import CloneOptions, CloneScope
from git_visualizer.infrastructure.git.advanced_clone import AdvancedClone
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from .test_repository_tabs import window
from .test_gui_main_flow import wait_until
from git_visualizer.presentation.dialogs.clone_repository_dialog import CloneRepositoryDialog
from git_visualizer.presentation.widgets.action_feedback import ActionFeedback

pytestmark=pytest.mark.skipif(os.name!="nt",reason="Native Windows clone proof")

class Recorder(GitRunner):
    def __init__(self):
        super().__init__()
        self.calls=[]
    def run_bytes(self,args,**kw):
        self.calls.append((tuple(args),kw.get("read_only",True),
                           (kw.get("environment") or {}).get("GIT_ALLOW_PROTOCOL")))
        return super().run_bytes(args,**kw)

def svc(runner=None):
    return RepositoryService(lambda p: GitRepository(runner or GitRunner(),p))

@pytest.fixture
def origin(make_repo,git,tmp_path):
    root=make_repo("source",commits=3)
    git(root,"branch","topic","HEAD~1")
    git(root,"tag","tag-only")
    git(root,"config","core.autocrlf","false")
    git(root,"checkout","topic")
    payload=b"synthetic payload"
    raw=(f"version https://git-lfs.github.com/spec/v1\noid sha256:{hashlib.sha256(payload).hexdigest()}\nsize {len(payload)}\n").encode()
    (root/".gitattributes").write_bytes(b"*.bin filter=lfs diff=lfs merge=lfs -text\n")
    (root/"payload.bin").write_bytes(raw)
    git(root,"add","--",".")
    git(root,"-c","user.name=T","-c","user.email=t@example.com","-c","commit.gpgsign=false","commit","-qm","pointer")
    git(root,"checkout","main")
    bare=tmp_path/"origin.git"
    git(root,"clone","--bare","--",str(root),str(bare))
    return root,bare,raw

def install_canonical_lfs(git,root,monkeypatch):
    cfg=Path(os.environ["HOME"])/".gitconfig"
    cfg.parent.mkdir(parents=True,exist_ok=True)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL",str(cfg))
    for k,v in (("filter.lfs.clean","git-lfs clean -- %f"),("filter.lfs.smudge","git-lfs smudge -- %f"),
                ("filter.lfs.process","git-lfs filter-process"),("filter.lfs.required","true")):
        git(root,"config","--global",k,v)
    return cfg

@pytest.mark.parametrize("branch,depth,scope,shallow,single",[
    ("topic",1,CloneScope.DEFAULT,True,True),
    ("topic",2,CloneScope.ALL,True,False),
    ("topic",None,CloneScope.SINGLE,False,True),
    ("topic",99,CloneScope.DEFAULT,False,True),
    (None,1,CloneScope.DEFAULT,True,True),
    ("topic",None,CloneScope.ALL,False,False),
])
def test_clone_options_real_local(origin,git,tmp_path,branch,depth,scope,shallow,single,monkeypatch):
    root,bare,raw=origin
    cfg=install_canonical_lfs(git,root,monkeypatch)
    cfg_before=cfg.read_bytes()
    target=tmp_path/"новый клон"
    record=Recorder()
    result=svc(record).clone_repository(source=str(bare),destination=target,
        options=CloneOptions(branch=branch,depth=depth,scope=scope))
    assert result.repository.current_branch==(branch or "main")
    assert result.clone_summary.shallow==shallow
    assert result.clone_summary.single==single
    if branch:
        assert (target/"payload.bin").read_bytes()==raw
    assert not (target/".git/lfs").exists()
    assert cfg.read_bytes()==cfg_before
    assert git(target,"rev-parse","HEAD").strip()==git(bare,"rev-parse",branch or "main").strip()
    calls=record.calls
    native=[args for args,writing,_ in calls if "clone" in args or "read-tree" in args]
    assert len(native)==2 and "clone" in native[0] and "read-tree" in native[1]
    assert [(args,allow) for args,read,allow in calls if not read]==[(native[0],"file"),(native[1],"")]
    assert "filter.lfs.process=" in native[1] and "--no-checkout" in native[0]
    assert not any(set(args)&{"fetch","pull","lfs","checkout","submodule","reset"} for args,_,_ in calls)

@pytest.mark.parametrize("kind",["tag-only","missing","stale","timeout","config","attributes","hooks","template","include","filter","ignored-depth","wrong-refspec","late-hook","post-checkout"])
def test_refusals_leave_no_claimed_success(origin,tmp_path,git,monkeypatch,kind):
    root,bare,raw=origin
    record=Recorder()
    target=tmp_path/"target"
    marker=tmp_path/"NEVER-RUN"
    home=Path(os.environ["HOME"]);home.mkdir(exist_ok=True,parents=True)
    cfg=home/".gitconfig";monkeypatch.setenv("GIT_CONFIG_GLOBAL",str(cfg))
    name="tag-only" if kind=="tag-only" else "does-not-exist" if kind=="missing" else "topic"
    if kind=="hooks":
        hooks=tmp_path/"hooks";hooks.mkdir()
        (hooks/"post-checkout").write_text("#!/bin/sh\nprintf bad > '"+str(marker).replace("\\","/")+"'\n")
        git(root,"config","--global","core.hooksPath",str(hooks))
    elif kind=="template":
        template=tmp_path/"template";(template/"hooks").mkdir(parents=True)
        (template/"hooks/post-checkout").write_text("#!/bin/sh\nprintf bad > '"+str(marker).replace("\\","/")+"'\n")
        git(root,"config","--global","init.templateDir",str(template))
    elif kind=="include":
        include=tmp_path/"include.cfg";include.write_text("[filter \"x\"]\nsmudge = invalid\n")
        git(root,"config","--global","include.path",str(include))
    elif kind=="filter":
        git(root,"config","--global","filter.evil.smudge","echo NEVER_RUN > '"+str(marker)+"'")
    elif kind=="attributes":
        git(root,"checkout","topic")
        (root/".gitattributes").write_text("*.bin filter=evil\n",encoding="utf-8")
        git(root,"add",".gitattributes")
        git(root,"-c","user.name=T","-c","user.email=t@example.com","commit","-qm","unknown attr")
        git(root,"push",str(bare),"topic")
    original=AdvancedClone.raw
    def changed(self,cwd,args,**kw):
        if kind=="ignored-depth" and "clone" in args and kw.get("write"):
            args=list(args)
            i=args.index("--depth")
            args[i:i+2]=["--single-branch"]
        result=original(self,cwd,args,**kw)
        if "clone" in args and kw.get("write"):
            if kind=="stale":
                (target/"competitor.txt").write_bytes(b"do not touch")
            if kind=="timeout":
                self.end=monotonic()-1
            if kind=="config":
                # A new unexpected local filter after transport, before proof.
                git(target,"config","filter.evil.smudge","echo NEVER_RUN")
            if kind=="wrong-refspec":
                git(target,"config","remote.origin.fetch","+refs/heads/*:refs/remotes/origin/*")
            if kind=="late-hook":
                hooks=tmp_path/"late-hooks";hooks.mkdir()
                (hooks/"post-checkout").write_text("#!/bin/sh\nprintf bad > '"+str(marker).replace("\\","/")+"'\n")
                git(target,"config","core.hooksPath",str(hooks))
        if kind=="post-checkout" and "read-tree" in args and kw.get("write"):
            (target/"external-after-checkout.txt").write_bytes(b"retain")
        return result
    monkeypatch.setattr(AdvancedClone,"raw",changed)
    with pytest.raises(RepositoryCloneError) as caught:
        svc(record).clone_repository(source=str(bare),destination=target,options=CloneOptions(branch=name,depth=1))
    assert not marker.exists()
    assert bool(any("read-tree" in args for args,_,_ in record.calls))==(kind=="post-checkout")
    if kind in ("hooks","template","include","filter"):
        assert not target.exists() and not any("clone" in args for args,_,_ in record.calls)
    elif kind=="missing":
        assert caught.value.target_exists
    else:
        assert target.is_dir() and caught.value.target_exists
        assert (target/"payload.bin").exists()==(kind=="post-checkout")
        if kind=="post-checkout":
            assert (target/"external-after-checkout.txt").read_bytes()==b"retain"
        if kind=="ignored-depth":
            assert caught.value.reason=="clone_depth"
        if kind=="wrong-refspec":
            assert caught.value.reason=="clone_refs"
        if kind=="stale":
            assert (target/"competitor.txt").read_bytes()==b"do not touch"

def test_no_recursive_gitlink(make_repo,git,tmp_path):
    root=make_repo()
    git(root,"update-index","--add","--cacheinfo","160000,"+"a"*40+",module")
    (root/".gitmodules").write_text('[submodule "module"]\npath = module\nurl = https://never.invalid/child.git\n')
    git(root,"add",".gitmodules")
    git(root,"-c","user.name=T","-c","user.email=t@example.com","commit","-qm","gitlink")
    target=tmp_path/"target"
    record=Recorder()
    svc(record).clone_repository(source=str(root),destination=target,options=CloneOptions(depth=1))
    assert (target/"module").is_dir() and not list((target/"module").iterdir())
    assert not (target/".git/modules").exists()
    assert not any("submodule" in args for args,_,_ in record.calls)

def test_existing_target_and_stale_parent(origin,tmp_path):
    root,bare,_=origin
    service=svc()
    target=tmp_path/"target";target.mkdir()
    with pytest.raises(CloneValidationError,match="target_exists"):
        service.clone_repository(source=str(bare),destination=target,options=CloneOptions(depth=1))
    assert not list(target.iterdir())
    parent=tmp_path/"parent";parent.mkdir()
    dst=parent/"new";plan=service.prepare_clone_target(dst)
    parent.rename(tmp_path/"old-parent");parent.mkdir()
    with pytest.raises(CloneValidationError,match="clone_stale"):
        service.clone_repository(source=str(bare),destination=dst,options=CloneOptions(depth=1),target_plan=plan)
    assert not dst.exists()

def test_gui_options_open_and_refuse(window,qt_app,origin,tmp_path,git,monkeypatch,app_settings):
    win,errors=window
    root,bare,raw=origin
    install_canonical_lfs(git,root,monkeypatch)
    pane=win.active_pane
    pane.start_screen.clone_button.click()
    dialog=pane.findChild(CloneRepositoryDialog)
    assert not dialog.options().advanced and not dialog.options_panel.isVisible()
    dialog.options_toggle.click()
    dialog.source_edit.setText(str(bare))
    bad=tmp_path/"tag"
    dialog.destination_edit.setText(str(bad))
    dialog.branch_edit.setText("tag-only")
    dialog.depth_spin.setValue(1)
    assert dialog.advanced_note.isVisible() and "не скачивается" in dialog.advanced_note.text()
    dialog.clone_button.click()
    wait_until(qt_app,lambda:not dialog.is_running,timeout=60)
    assert bad.exists() and win.tab_count==0 and not app_settings.recent_repositories()
    assert dialog.status_label.isVisible() and "ветку" in dialog.status_label.text()
    target=tmp_path/"good"
    dialog.destination_edit.setText(str(target));dialog.branch_edit.setText("topic");dialog.depth_spin.setValue(2)
    entered,release=Event(),Event()
    original=AdvancedClone.raw
    def hold(self,cwd,args,**kw):
        value=original(self,cwd,args,**kw)
        if "clone" in args and kw.get("write"):
            entered.set()
            assert release.wait(50)
        return value
    monkeypatch.setattr(AdvancedClone,"raw",hold)
    calls=[];runner_run=GitRunner.run
    def recorded(self,args,**kw):
        if kw.get("cwd") is not None and Path(kw["cwd"])==target:
            calls.append(tuple(args))
        return runner_run(self,args,**kw)
    monkeypatch.setattr(GitRunner,"run",recorded)
    try:
        dialog.clone_button.click()
        wait_until(qt_app,entered.is_set,timeout=60)
        task=next(t for t in win.runner.active_tasks() if t.name=="clone-repository")
        assert any(k.startswith("destination-parent:") for k in task.resources)
        assert not win.request_open(str(target))
        assert win.tab_count==0 and not app_settings.recent_repositories()
    finally:
        release.set()
    wait_until(qt_app,lambda:win.tab_count==1 and win.active_pane.workspace_page.workspace_data is not None
               and not win.runner.active_tasks(),timeout=100)
    assert win.active_pane.controller.repository.path==target
    assert (target/"payload.bin").read_bytes()==raw and not (target/".git/lfs").exists()
    assert str(target) in app_settings.recent_repositories()
    assert all("filter.lfs.process=" in args for args in calls if "status" in args)
    notice=win.active_pane.findChild(ActionFeedback,"action_feedback")
    assert notice is not None and "shallow" in notice.body.text() and "LFS payload не скачивался" in notice.body.text()
    assert git(target,"rev-parse","--is-shallow-repository").strip()=="true"
    assert git(target,"config","--get-all","remote.origin.fetch").strip()=="+refs/heads/topic:refs/remotes/origin/topic"
    assert git(target,"config","branch.topic.remote").strip()=="origin"
    win.request_close_tab(0)
    wait_until(qt_app,lambda:win.tab_count==0 and not win.runner.active_tasks(),timeout=60)
    pane=win.active_pane
    pane.start_screen.clone_button.click()
    plain=pane.findChild(CloneRepositoryDialog)
    default_target=tmp_path/"ordinary"
    plain.source_edit.setText(str(bare));plain.destination_edit.setText(str(default_target))
    assert not plain.options().advanced
    plain.clone_button.click()
    wait_until(qt_app,lambda:win.tab_count==1 and win.active_pane.workspace_page.workspace_data is not None
               and not win.runner.active_tasks(),timeout=100)
    assert win.active_pane.controller.repository.path==default_target
    assert git(default_target,"rev-parse","--is-shallow-repository").strip()=="false"
    assert git(default_target,"config","--get-all","remote.origin.fetch").strip()=="+refs/heads/*:refs/remotes/origin/*"
    assert str(default_target) in app_settings.recent_repositories() and str(bad) not in app_settings.recent_repositories()
    assert not errors

def test_branch_beats_same_named_tag(origin,tmp_path,git):
    root,bare,raw=origin
    git(bare,"tag","topic","main")
    target=tmp_path/"both"
    result=svc().clone_repository(source=str(bare),destination=target,options=CloneOptions(branch="topic",depth=1))
    assert result.repository.current_branch=="topic"
    assert result.repository.head_commit==git(bare,"rev-parse","refs/heads/topic").strip()
    assert (target/"payload.bin").read_bytes()==raw


def test_reparse_parent_refused_before_transport(origin,tmp_path):
    import subprocess
    root,bare,_=origin
    physical=tmp_path/"physical";physical.mkdir()
    alias=tmp_path/"alias"
    subprocess.run(["cmd.exe","/d","/c","mklink","/J",str(alias),str(physical)],check=True,capture_output=True)
    try:
        record=Recorder()
        with pytest.raises(CloneValidationError,match="clone_parent"):
            svc(record).clone_repository(source=str(bare),destination=alias/"target",options=CloneOptions(depth=1))
        assert not record.calls and not list(physical.iterdir())
    finally:
        alias.rmdir()
