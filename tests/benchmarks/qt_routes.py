"""Production Qt benchmark harness: instrumentation only, not product changes."""
from pathlib import Path
import argparse,collections,ctypes,functools,gc,hashlib,json,math,os,shutil,subprocess,sys,threading,time
from ctypes import wintypes
PROCESS_START=time.perf_counter()
base=Path(os.environ["GV_BENCH_ROOT"]).resolve()
assert (base/".gv-benchmark-root").read_text().strip()=="git-visualizer-benchmark-v1"
assert Path(os.environ["HOME"]).resolve().is_relative_to(base)
assert Path(os.environ["TEMP"]).resolve().is_relative_to(base)
source=Path(os.environ["GV_BENCH_SOURCE"]).resolve()
assert source.is_dir() and source.name=="src"
sys.path.insert(0,str(source))
import git_visualizer.main as appmain
assert Path(appmain.__file__).resolve().is_relative_to(source)
from PySide6.QtCore import QSettings,QTimer,QCoreApplication,QEvent,Qt
from PySide6.QtWidgets import QApplication,QFileDialog,QMessageBox,QWidget
from git_visualizer.main import build_main_window
from git_visualizer.presentation.settings import AppSettings
from git_visualizer.presentation.windows.main_window import MainWindow as Pane
from git_visualizer.presentation.workers.task_runner import TaskRunner
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.git_logging import git_subcommand
from git_visualizer.application.services.local_refresh_service import LocalRefreshService
from git_visualizer.application.services.operation_service import GitOperationService
from git_visualizer.application.services.graph_service import GraphService
from git_visualizer.infrastructure.git import bisect,submodules
from git_visualizer.domain.models.bisect import BisectPhase

lab=base/"fixtures"
assert lab.resolve().is_relative_to(base)
fixture_manifest=json.loads((base/"reports/fixtures.json").read_text(encoding="utf-8"))
manifest={x["name"]:x for x in fixture_manifest["fixtures"]}
small=fixture_manifest["small"]
parser=argparse.ArgumentParser()
parser.add_argument("--git",choices=("current","old"),required=True)
parser.add_argument("--hot",type=int,default=10)
parser.add_argument("--run-id",required=True)
parser.add_argument("--cold",choices=("L","L-linked-0"),default=None)
parser.add_argument("--lifecycle",action="store_true")
parser.add_argument("--coordinated",action="store_true",help="Wait for GO at each rep; paired runner keeps peer idle")
parser.add_argument("--diagnostic",action="store_true",help="Disable local refresh for diagnostic series only")
args=parser.parse_args()
assert args.run_id.replace("-","").replace("_","").isalnum()
run_root=base/"temp"/args.run_id
run_root.mkdir(exist_ok=False)
output=base/"reports"/f"{args.run_id}.jsonl"
assert not output.exists()
rep=-1
mode="diagnostic" if args.diagnostic else "default-refresh"
def append(row):
    row.update(run=args.run_id,rep=rep,git=args.git,mode=mode,source=os.environ["GV_BENCH_SHA"])
    with output.open("a",encoding="utf-8") as f:f.write(json.dumps(row,ensure_ascii=False)+"\n")

env=dict(os.environ,LC_ALL="C",GIT_TERMINAL_PROMPT="0",GIT_CONFIG_NOSYSTEM="1",GIT_ALLOW_PROTOCOL="file",GIT_OPTIONAL_LOCKS="0")
exe=str(Path(os.environ["GV_BENCH_CURRENT_GIT"] if args.git=="current" else os.environ["GV_BENCH_OLD_GIT"]).resolve())
assert Path(shutil.which("git.exe")).resolve()==Path(exe)
def g(p,*args):
    r=subprocess.run([exe,*args],cwd=p,env=env,capture_output=True,timeout=300,creationflags=subprocess.CREATE_NO_WINDOW)
    assert r.returncode==0,(args[0],r.returncode,r.stderr[:300])
    return r.stdout
def copy_fixture(name):
    p=run_root/f"{name}-{rep}"
    assert (lab/name).resolve().is_relative_to(lab.resolve())
    assert p.resolve().is_relative_to(run_root)
    shutil.copytree(lab/name,p,copy_function=shutil.copy2)
    return p
target=small["submodule"]["target"];older=small["submodule"]["older"]
pointer_sha=small["lfs"]["pointer_sha256"]

app=QApplication.instance() or QApplication([])
app.setOrganizationName("BenchmarkFixture");app.setApplicationName("BenchmarkFixture")
QMessageBox.question=lambda *a,**kw:QMessageBox.StandardButton.Yes
errors=[]
Pane._show_error=lambda self,title,error,**kw:errors.append(type(error).__name__)
Pane._confirm_bulk_operation=lambda *a:True
clock=time.perf_counter
phase=None; records=[]; tls=threading.local(); children=[]
lock=threading.Lock()
def event(kind,**kwargs):
    if phase is not None or getattr(tls,"work",None) is not None:
        with lock:records.append(dict(phase=phase,kind=kind,**kwargs))
oldsubmit=TaskRunner.submit
def submit(self,work,**kw):
    name=kw.get("name") or getattr(work,"__name__","task")
    captured=phase
    rec={"phase":captured,"kind":"task","name":name,"submit":clock()}
    with lock:records.append(rec)
    def tracked():
        rec["start"]=clock();tls.work=rec
        try:return work()
        finally:rec["end"]=clock();tls.work=None
    task=oldsubmit(self,tracked,**kw)
    if task is None:rec["refused"]=True
    else:task.finished.connect(lambda:rec.update(finished=clock()))
    return task
TaskRunner.submit=submit
oldexec=GitRunner._execute
def execute(self,command,**kw):
    t=clock()
    try:
        result=oldexec(self,command,**kw);return result
    finally:
        event("git",name=git_subcommand(command[1:]),start=t,end=clock(),
              task=getattr(tls,"work",None)["name"] if getattr(tls,"work",None) else "outside")
GitRunner._execute=execute
# Instrument the actual launcher without changing its arguments, timing or containment.
from git_visualizer.infrastructure.git import git_runner as runner_module
from git_visualizer.infrastructure.git._windows_process_tree import WindowsJob
OriginalPopen=subprocess.Popen
class MeasuredPopen(OriginalPopen):
    def __init__(self,*a,**kw):
        active=getattr(tls,"work",None) is not None or phase is not None
        t=clock()
        super().__init__(*a,**kw)
        if active:
            event("launch",name="create_process",start=t,end=clock())
            with lock:children.append(self.pid)
subprocess.Popen=MeasuredPopen
def timed_launch(owner, attr, metric):
    old=getattr(owner,attr)
    @functools.wraps(old)
    def wrapped(*a,**kw):
        t=clock()
        try:return old(*a,**kw)
        finally:event("launch",name=metric,start=t,end=clock())
    setattr(owner,attr,wrapped)
if hasattr(runner_module,"create_suspended"):
    from git_visualizer.infrastructure.git import _windows_primary_process as primary
    # Same event boundaries, with the retained primary handle rather than
    # Popen's discarded thread. Legacy Popen remains instrumented above.
    original_init=primary.PrimaryProcess.__init__
    def measured_init(self,*a,**kw):
        active=getattr(tls,"work",None) is not None or phase is not None
        t=clock()
        original_init(self,*a,**kw)
        if active:
            event("launch",name="create_process",start=t,end=clock())
            with lock:children.append(self.pid)
    primary.PrimaryProcess.__init__=measured_init
    timed_launch(WindowsJob,"assign_handle","assign_job")
    timed_launch(primary,"resume_primary_thread","resume_thread")
    timed_launch(primary,"resume_suspended_process","resume_thread")
else:
    timed_launch(WindowsJob,"assign","assign_job")
    timed_launch(runner_module,"resume_suspended_process","resume_thread")

# Nested checkpoints kept separate, never added to Git/wall totals.
def trace(cls,method,label=None):
    if not hasattr(cls,method):return
    old=getattr(cls,method)
    @functools.wraps(old)
    def wrap(*a,**kw):
        t=clock()
        try:return old(*a,**kw)
        finally:event("span",name=label or f"{cls.__name__}.{method}",start=t,end=clock())
    setattr(cls,method,wrap)
for cls,names in ((LocalRefreshService,["collect","verify_manual_evidence"]),(GitOperationService,["get_snapshot"]),(GraphService,["build_layout"])):
    for name in names:trace(cls,name)
for module,methods in ((bisect,["_prepare","_guard","_read_owned","_run","_settle","owned_state"]),
                       (submodules,["_fresh","_child","_writer_proof","_late","_parent_evidence","_parent_write_guard","inspect","checkout"])):
    for cls in vars(module).values():
        if isinstance(cls,type) and cls.__module__==module.__name__:
            for name in methods:
                if name in vars(cls):trace(cls,name)

def wait(pred,timeout=120):
    end=clock()+timeout
    while not pred():
        if clock()>end:raise TimeoutError("ready gate not reached")
        app.processEvents();time.sleep(.005)
    app.processEvents()
def union(intervals):
    pairs=sorted((a,b) for a,b in intervals if b>=a)
    if not pairs:return 0
    total=0;a,b=pairs[0]
    for x,y in pairs[1:]:
        if x>b:total+=b-a;a,b=x,y
        else:b=max(b,y)
    return total+b-a
def durations(rows,begin,end):
    return sum(x[end]-x[begin] for x in rows if begin in x and end in x)
def ms(x):return round(x*1000,2)
report=[]
def measure(label,action,predicate,oracle=lambda:True,timeout=120):
    global phase
    ticks=[];timer=QTimer();timer.setInterval(50);timer.timeout.connect(lambda:ticks.append(clock()))
    phase=f"{rep}:{label}";begin=clock();timer.start();ticks.append(begin)
    success=False;reason=None
    try:
        action();wait(predicate,timeout=timeout);success=True
    except Exception as e:
        reason=type(e).__name__
    end=clock();ticks.append(end);timer.stop();phase=None
    if success:
        try:assert oracle()
        except BaseException as e:
            success=False; reason=type(e).__name__
            print("ORACLE FAILURE",label,str(e)[:160],flush=True)
    # Retain all overlapping operations, including a background task queued before the click.
    rows=[r for r in records if r.get("start",r.get("submit",end))<=end and r.get("end",r.get("finished",end))>=begin]
    tasks=[r for r in rows if r["kind"]=="task" and "start" in r and "end" in r]
    git=[r for r in rows if r["kind"]=="git"]
    spans=[r for r in rows if r["kind"]=="span"]
    launch=[r for r in rows if r["kind"]=="launch"]
    def clipped(x): return (max(begin,x["start"]),min(end,x["end"]))
    def elapsed(x): return max(0,clipped(x)[1]-clipped(x)[0])
    def relative(x,key): return ms(x[key]-begin) if key in x else None
    inter=sorted((b-a)*1000 for a,b in zip(ticks,ticks[1:]))
    vals={
        "label":label,"ready":success,"reason":reason,"wall_ms":ms(end-begin),"git_calls":len(git),
        "git_sum_ms":ms(sum(elapsed(r) for r in git)),"git_union_ms":ms(union([clipped(r) for r in git])),
        "launch_sum_ms":{k:ms(sum(elapsed(r) for r in launch if r["name"]==k)) for k in ("create_process","assign_job","resume_thread")},
        "worker_sum_ms":ms(sum(elapsed(r) for r in tasks)),"worker_union_ms":ms(union([clipped(r) for r in tasks])),
        "queue_sum_ms":ms(durations(tasks,"submit","start")),
        "apply_after_worker_sum_ms":ms(durations(tasks,"end","finished")),
        "ready_after_last_worker_ms":ms(max(0,end-max((r["end"] for r in tasks),default=begin))),
        "heartbeat_p95_ms":round(inter[math.ceil(.95*len(inter))-1],2) if inter else None,
        "heartbeat_max_ms":round(inter[-1],2) if inter else None,
        "git_types":dict(collections.Counter(r["name"] for r in git)),
        "tasks":[{"name":r["name"],"queue_ms":ms(r["start"]-r["submit"]),
                  "worker_ms":ms(r["end"]-r["start"]),
                  "apply_ms":ms(r.get("finished",r["end"])-r["end"])} for r in tasks],
        "nested_spans":[{"name":r["name"],"ms":ms(r["end"]-r["start"])} for r in spans],
        "raw_intervals":[{"kind":r["kind"],"name":r["name"],"submit_ms":relative(r,"submit"),"start_ms":relative(r,"start"),"end_ms":relative(r,"end"),"finished_ms":relative(r,"finished")} for r in rows],
        "heartbeat_intervals_ms":[round(x,2) for x in inter]
    }
    report.append(vals)
    print(json.dumps({"rep":rep,"label":label,"ready":success,"wall_ms":vals["wall_ms"],"git_calls":vals["git_calls"],"reason":reason},ensure_ascii=False),flush=True)
    append(vals)
    if not success: raise RuntimeError(f"pilot {label} {reason}")
    return vals

def new_win(label):
    storage=QSettings(str(run_root/f"{label}-{rep}.ini"),QSettings.Format.IniFormat)
    settings=AppSettings(storage);settings.set_history_limit(1000);settings.set_auto_refresh_enabled(not args.diagnostic)
    win=build_main_window(settings);win.resize(1280,800);win.show();win.activateWindow()
    win._confirm=lambda *a:True;wait(lambda:win.active_pane.start_screen.open_button.isEnabled(),timeout=30)
    if not args.diagnostic:
        # Offscreen generates no real focus on some Qt builds; make only the
        # active-window condition explicit, preserving real watcher/poll/debounce.
        app.processEvents()
        if not win.refresh_coordinator.active_visible:
            win.refresh_coordinator.set_active_visible(True)
            append({"label":"offscreen-focus-adapter","ready":True})
    return win
def drained(win):return not win.runner.active_tasks() and not win._pending_open
def open_repo(win,path,label,expected,fixture=None,dirty=False):
    QFileDialog.getExistingDirectory=lambda *a,**kw:str(path)
    button=win.plus_button if win.tab_count else win.active_pane.start_screen.open_button
    prior=win.tab_count
    def ready():
        if win.tab_count!=prior+1:return False
        pane=win.active_pane
        return (pane.controller.workspace is not None and pane.controller.displayed_operation is not None
                and pane.workspace_page.graph_view.commit_count==expected
                and not pane.workspace_page.graph_view.is_building and drained(win))
    expected_head=(manifest[fixture]["last_oid"] if fixture else g(path,"rev-parse","HEAD").decode().strip())
    def oracle():
        pane=win.active_pane;ctrl=pane.controller;data=pane.workspace_page.workspace_data
        assert ctrl.repository.head_commit==expected_head and data.repository.head_commit==expected_head
        assert pane.workspace_page.graph_view.commit_count==expected
        assert ctrl.displayed_operation is not None
        if fixture is not None:
            rows=manifest[fixture]["oracles"][args.git]
            assert [c.hash for c in data.commits]==rows["graph"], "history order"
            assert {b.ref_name:b.commit_hash for b in data.branches}==dict(r.split("\0") for r in rows["refs"]), "branch identity"
            assert {t.ref_name:t.object_hash for t in data.tags}==dict(r.split("\0") for r in rows["tags"]), "tag identity"
            assert set(pane.workspace_page.graph_view._node_items)==set(rows["graph"])
            if dirty:
                assert len(ctrl.displayed_operation.changes)==120
                assert sum(x.is_unstaged for x in ctrl.displayed_operation.changes)==100
                assert sum(x.is_staged for x in ctrl.displayed_operation.changes)==20
            else:assert not ctrl.displayed_operation.changes
        if not args.diagnostic:
            assert win.refresh_coordinator.enabled
        return True
    def choose_and_open():
        if prior and hasattr(win,"_repository_chooser"):
            # Secondary openings now have the same recent/favorite chooser as
            # production. Exercise its native folder-picker continuation.
            QTimer.singleShot(0,lambda:win._repository_chooser.browse_button.click())
        button.click()
    measure(label,choose_and_open,ready,oracle,timeout=150)
    return win.active_pane
def close(win):
    wait(lambda:drained(win),timeout=120)
    win.close();wait(lambda:not win.isVisible(),timeout=60)
    win.deleteLater()
    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents()


def native_refs(path):
    return g(path,"for-each-ref","--format=%(refname)%00%(objectname)","refs/heads","refs/remotes","refs/tags")
def ready_focus(win):
    win.activateWindow();app.processEvents()
    if not args.diagnostic and not win.refresh_coordinator.active_visible:
        win.refresh_coordinator.set_active_visible(True)
        append({"label":"offscreen-focus-adapter","ready":True})
def suite():
    s=copy_fixture("S")
    parent=copy_fixture("S-submodule");child=parent/"module [a]"
    assert Path(g(child,"rev-parse","--show-toplevel").decode().strip()).resolve()==child.resolve()
    adm=Path(g(child,"rev-parse","--absolute-git-dir").decode().strip()).resolve()
    assert adm.is_relative_to(parent.resolve())
    lfsroot=lab/"S-lfs"
    win=new_win("S")
    p=open_repo(win,s,"S-open",3,fixture="S");ctrl=p.controller;graph=p.workspace_page.graph_view
    m=manifest["S"];first=m["root_oid"];middle=m["middle_oid"];last=m["last_oid"]
    ref_before=native_refs(s);raw_before=(s/".git/index").read_bytes()
    try:
        menu=graph.build_commit_menu(last)
        act=next(a for a in menu.actions() if a.objectName()=="graph_bisect")
        act.trigger();d=p._branch_review_dialog
        d.good.setCurrentIndex(d.good.findData(first))
        measure("S-bisect-preview",d.retry.click,lambda:d.preview is not None and d.apply.isEnabled() and drained(win),
                lambda:d.preview.good==first and d.preview.bad==last)
        measure("S-bisect-start",d.apply.click,lambda:p.operation_dialog.isVisible() and not ctrl.confirmed_write_busy and
                ctrl.operation_state is not None and ctrl.operation_state.bisect is not None and
                p.operation_dialog.bisect_good_button.isEnabled() and drained(win),
                lambda:ctrl.operation_state.bisect.candidate==middle and g(s,"rev-parse","HEAD").decode().strip()==middle)
        od=p.operation_dialog;p._confirm_operation=lambda q:True
        measure("S-bisect-good",od.bisect_good_button.click,lambda:ctrl.operation_state is not None and
                ctrl.operation_state.bisect.phase is BisectPhase.FOUND and od.bisect_finish_button.isEnabled() and
                not ctrl.confirmed_write_busy and drained(win),lambda:ctrl.operation_state.bisect.found==last)
        measure("S-bisect-finish",od.bisect_finish_button.click,lambda:ctrl.operation_state is None and not ctrl.confirmed_write_busy and drained(win),
                lambda:g(s,"rev-parse","HEAD").decode().strip()==last and g(s,"symbolic-ref","--short","HEAD")==b"main\n"
                and g(s,"status","--porcelain=v1","-z")==b"" and native_refs(s)==ref_before
                and g(s,"for-each-ref","refs/bisect")==b"")
    finally:close(win)

    win=new_win("sub")
    p=open_repo(win,parent,"S-submodule-parent-open",2)
    try:
        win.actions["submodules"].trigger();d=p._submodules_dialog
        wait(lambda:d.snapshot is not None and not d._busy and drained(win))
        d.table.selectRow(0)
        head_before=g(parent,"rev-parse","HEAD"); index_before=(parent/".git/index").read_bytes()
        parent_refs=native_refs(parent)
        measure("S-submodule-inspect",d.inspect_button.click,
                lambda:d.detail is not None and not d._busy and d.checkout_button.isEnabled() and drained(win),
                lambda:d.detail.oid==older and d.detail.plan.target_oid==target and (parent/".git/index").read_bytes()==index_before)
        measure("S-submodule-checkout",d.checkout_button.click,lambda:not d._busy and d.detail is not None and d.detail.oid==target and drained(win),
                lambda:g(child,"rev-parse","HEAD").decode().strip()==target and g(parent,"rev-parse","HEAD")==head_before
                and (parent/".git/index").read_bytes()==index_before and native_refs(parent)==parent_refs and g(child,"status","--porcelain=v1","-z")==b"")
        d.close()
    finally:close(win)

    win=new_win("lfs")
    p=open_repo(win,lfsroot,"S-lfs-open",2)
    try:
        measure("S-worktree-list",win.actions["worktrees"].trigger,lambda:p._worktrees_dialog is not None and p._worktrees_dialog.snapshot is not None
                and not p._worktrees_dialog._busy and drained(win),lambda:len(p._worktrees_dialog.snapshot.entries)==1)
        p._worktrees_dialog.close()
        win.actions["lfs"].trigger();d=p._lfs_dialog
        wait(lambda:d.overview is not None and not d.busy and drained(win))
        d.table.setCurrentCell(0,0)
        measure("S-lfs-inspect",d.inspect_button.click,lambda:d.detail is not None and not d.busy and drained(win),
                lambda:d.detail.ready and hashlib.sha256((lfsroot/"a[b].bin").read_bytes()).hexdigest()==pointer_sha)
        d.close()
    finally:close(win)

    for name in ("M","L"):
        win=new_win(name)
        p=open_repo(win,lab/name,f"{name}-open",1000,fixture=name);ctrl=p.controller
        oracle=manifest[name]["oracles"][args.git]
        try:
            overlay=p.search_overlay
            p.workspace_page.details_panel.search_button.click()
            overlay.query_edit.setText("bench-needle")
            measure(f"{name}-search-first",overlay.search_button.click,lambda:overlay.result_count==100 and not overlay.is_loading and drained(win),
                    lambda:overlay.has_more and overlay.results_tree.topLevelItemCount()==100 and
                    [overlay.results_tree.topLevelItem(i).data(0,Qt.ItemDataRole.UserRole) for i in range(100)]==oracle["search"])
            overlay.hide()
            head=manifest[name]["last_oid"]
            p.workspace_page.graph_view.commit_selected.emit(head)
            details=p.workspace_page.details_panel
            wait(lambda:len(details.files)==1 and drained(win))
            path=manifest[name]["records"][args.git]["diff"][1]
            def diff_oracle():
                actual=p.diff_overlay.diff_view.text.encode("utf-8")
                assert details.selected_file.path==path
                assert hashlib.sha256(actual).hexdigest()==oracle["diff_sha256"], "exact Diff bytes"
                return True
            measure(f"{name}-diff",lambda:details.files_tree.setCurrentItem(details.files_tree.topLevelItem(0)),
                    lambda:bool(p.diff_overlay.diff_view.text) and not p.diff_overlay.isHidden() and drained(win),diff_oracle)
            p.diff_overlay.hide()
            if name=="L":
                coord=win.refresh_coordinator
                if args.diagnostic:
                    # Only diagnostic mode is allowed to suppress background activity.
                    coord.host.removeEventFilter(coord);coord.watcher.blockSignals(True)
                    coord.set_enabled(True);coord.set_active_visible(True);coord.poll.stop()
                else:
                    ready_focus(win)
                    assert coord.enabled and coord.active_visible, "active local-refresh required"
                wait(lambda:drained(win) and coord.queue.inflight is None and not coord.queue.pending,timeout=150)
                file=lab/name/"d000"/"f00000.txt"
                before=file.read_bytes();file.write_bytes(b"fixture refresh\n")
                applied=[];ctrl.local_refresh_applied.connect(applied.append)
                def fresh():
                    return bool(applied) and drained(win) and coord.queue.inflight is None and not coord.queue.pending and any(
                        x.path=="d000/f00000.txt" and x.is_unstaged for x in ctrl.displayed_operation.changes)
                try:
                    measure("L-local-refresh",p.workspace_page.top_bar.refresh_button.click,fresh,
                            lambda:not applied[-1].graph_changed and len(ctrl.displayed_operation.changes)==1)
                finally:file.write_bytes(before)
                assert g(lab/name,"status","--porcelain=v1","-z")==b""
                if args.diagnostic:coord.set_enabled(False)
                else:
                    # Restore the controlled changed file and refresh through production before
                    # the next route, so the oracle for the original tab is fresh.
                    p.workspace_page.top_bar.refresh_button.click()
                    wait(lambda:drained(win) and coord.queue.inflight is None and not coord.queue.pending
                         and not ctrl.displayed_operation.changes,timeout=150)
                p.workspace_page.changes_panel.stash_panel.message_edit.setText("fixture draft main")
                selected=p.selected_commit_hash
                linked=lab/"L-linked-0"
                second=open_repo(win,linked,"L-linked-open",1000,fixture="L")
                second.workspace_page.changes_panel.stash_panel.message_edit.setText("fixture draft linked")
                assert second.controller.location.common_dir.key==p.controller.location.common_dir.key
                third=open_repo(win,lab/"L-linked-1","L-linked-dirty-open",1000,fixture="L",dirty=True)
                assert third.controller.location.common_dir.key==p.controller.location.common_dir.key
                win.tab_bar.setCurrentIndex(0)
                wait(lambda:win.active_pane is p and drained(win))
                assert p.workspace_page.changes_panel.stash_panel.message_edit.text()=="fixture draft main" and p.selected_commit_hash==selected
                measure("L-linked-switch",lambda:win.tab_bar.setCurrentIndex(1),
                        lambda:win.active_pane is second and drained(win),
                        lambda:second.workspace_page.changes_panel.stash_panel.message_edit.text()=="fixture draft linked"
                        and p.workspace_page.changes_panel.stash_panel.message_edit.text()=="fixture draft main"
                        and second.controller.location.common_dir.key==p.controller.location.common_dir.key)
        finally:close(win)

# Directly measure Windows process handles and private/current working set; no third-party dependency.
k32=ctypes.WinDLL("kernel32",use_last_error=True)
psapi=ctypes.WinDLL("psapi",use_last_error=True)
k32.GetCurrentProcess.restype=wintypes.HANDLE
k32.GetProcessHandleCount.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
k32.GetProcessHandleCount.restype=wintypes.BOOL
class PMC(ctypes.Structure):
    _fields_=[("cb",wintypes.DWORD),("PageFaultCount",wintypes.DWORD)]+[(s,ctypes.c_size_t) for s in ("PeakWorkingSetSize","WorkingSetSize","QuotaPeakPagedPoolUsage","QuotaPagedPoolUsage","QuotaPeakNonPagedPoolUsage","QuotaNonPagedPoolUsage","PagefileUsage","PeakPagefileUsage","PrivateUsage")]
psapi.GetProcessMemoryInfo.argtypes=[wintypes.HANDLE,ctypes.POINTER(PMC),wintypes.DWORD]
psapi.GetProcessMemoryInfo.restype=wintypes.BOOL
class PE(ctypes.Structure):
    _fields_=[("dwSize",wintypes.DWORD),("cntUsage",wintypes.DWORD),("th32ProcessID",wintypes.DWORD),("th32DefaultHeapID",ctypes.c_size_t),("th32ModuleID",wintypes.DWORD),("cntThreads",wintypes.DWORD),("th32ParentProcessID",wintypes.DWORD),("pcPriClassBase",wintypes.LONG),("dwFlags",wintypes.DWORD),("szExeFile",wintypes.WCHAR*260)]
k32.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD];k32.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
for api in (k32.Process32FirstW,k32.Process32NextW):
    api.argtypes=[wintypes.HANDLE,ctypes.POINTER(PE)];api.restype=wintypes.BOOL
k32.CloseHandle.argtypes=[wintypes.HANDLE];k32.CloseHandle.restype=wintypes.BOOL
def descendant_count():
    h=k32.CreateToolhelp32Snapshot(2,0)
    if h==ctypes.c_void_p(-1).value:raise OSError(ctypes.get_last_error())
    rows={}
    try:
        e=PE();e.dwSize=ctypes.sizeof(e)
        ok=k32.Process32FirstW(h,ctypes.byref(e))
        while ok:
            rows[int(e.th32ProcessID)]=int(e.th32ParentProcessID)
            ok=k32.Process32NextW(h,ctypes.byref(e))
    finally:k32.CloseHandle(h)
    ours={os.getpid()}
    while True:
        follow={pid for pid,parent in rows.items() if parent in ours}
        if follow<=ours:break
        ours|=follow
    # Retain identity of seen child ids in this process only, never publish PID/paths.
    return len((ours-{os.getpid()}) | set(children).intersection(rows))
def sample_resources():
    QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents();gc.collect()
    h=k32.GetCurrentProcess();n=wintypes.DWORD();mem=PMC();mem.cb=ctypes.sizeof(mem)
    assert k32.GetProcessHandleCount(h,ctypes.byref(n))
    assert psapi.GetProcessMemoryInfo(h,ctypes.byref(mem),mem.cb)
    return dict(handles=n.value,working_set_bytes=mem.WorkingSetSize,private_bytes=mem.PrivateUsage,
                top_level_windows=len(app.topLevelWidgets()),descendants=descendant_count())
def lifecycle():
    from git_visualizer.presentation.windows.action_registry import ActionRegistry
    from git_visualizer.presentation.workers.auto_fetch import AutoFetchCoordinator
    from git_visualizer.presentation.workers.auto_refresh import LocalRefreshCoordinator
    probe=QWidget();tracked=set();late=collections.Counter();measuring=False
    def track(cls,method):
        orig=getattr(cls,method)
        @functools.wraps(orig)
        def wrapper(self,*a,**kw):
            if measuring and id(self) in tracked and (method!="_visibility_changed" and a[0] is probe or method=="_visibility_changed"):
                late[method]+=1
            return orig(self,*a,**kw)
        setattr(cls,method,wrapper)
    for cls in (ActionRegistry,AutoFetchCoordinator):track(cls,"eventFilter")
    for cls in (AutoFetchCoordinator,LocalRefreshCoordinator):track(cls,"_visibility_changed")
    def cycle(i):
        w=new_win(f"cycle-{i}")
        open_repo(w,lab/"S",f"lifecycle-open-{i}",3,fixture="S")
        tracked.update(id(x) for x in (w.action_registry,w.auto_fetch_coordinator,w.refresh_coordinator))
        wait(lambda:drained(w))
        w.auto_fetch_coordinator._defer(250,lambda:late.update(["deferred_network_retry"]))
        w.auto_fetch_coordinator.visibility_timer.start(250)
        w.refresh_coordinator.visibility_timer.start(250)
        w.action_registry.schedule_sync()
        assert w.close();wait(lambda:not w.isVisible())
        assert w._accepted_close and w.action_registry._closed and w.auto_fetch_coordinator.closed and w.refresh_coordinator.closed
        assert not w.auto_fetch_coordinator._deferred and not w.auto_fetch_coordinator.timer.isActive()
        assert not w.refresh_coordinator.timer.isActive() and not w.refresh_coordinator.poll.isActive()
        assert not w.refresh_coordinator.watcher.files() and not w.refresh_coordinator.watcher.directories()

        # Keep wrappers alive until explicit signal probe as in regression test.
        return w
    def sample_closed(w):
        nonlocal measuring
        measuring=True
        try:
            for _ in range(20):QCoreApplication.sendEvent(probe,QEvent(QEvent.Type.User))
            app.applicationStateChanged.emit(Qt.ApplicationState.ApplicationActive)
            app.processEvents()
        finally:measuring=False
        tracked.clear()
        w.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents()
        # A deferred callback should not survive close; pump all queued 250ms timers.
        deadline=clock()+.30
        while clock()<deadline:app.processEvents();time.sleep(.005)
        # Evidence already persisted, discard profiler allocations before memory sampling.
        records.clear();report.clear()
    global rep
    rep=0;calibration=[]
    for i in range(3):
        w=cycle(i);sample_closed(w);del w;calibration.append(sample_resources());children.clear()
    rep=1;samples=[]
    for i in range(24):
        w=cycle(i+3);sample_closed(w);del w;samples.append(sample_resources());children.clear()
    append({"label":"lifecycle","ready":True,"calibration":calibration,"samples":samples,"late_callbacks":sum(late.values())})
    print("LIFECYCLE",json.dumps({"calibration":calibration,"last":samples[-1],"late":dict(late)}),flush=True)
    probe.deleteLater();QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
if args.cold:
    rep=1
    win=new_win("cold")
    try:
        open_repo(win,lab/args.cold,f"cold-{args.cold}",1000,fixture="L")
        append({"label":"cold-process-ready","ready":True,"wall_ms":ms(clock()-PROCESS_START)})
        print("COLD_READY",flush=True)
    finally:close(win)
elif args.lifecycle:
    lifecycle()
else:
    for rep in range(args.hot+1):
        if args.coordinated:
            print("READY_REP",rep,flush=True)
            if sys.stdin.readline().strip()!="GO": raise RuntimeError("paired series cancelled")
        begin=clock()
        suite()
        append({"label":"iteration-complete","ready":True,"wall_ms":ms(clock()-begin),"resources":sample_resources()})
        print("ITERATION_COMPLETE",rep,"seconds",round(clock()-begin,3),flush=True)
        records.clear();children.clear();report.clear()
assert not errors, errors
