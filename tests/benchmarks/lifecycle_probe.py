"""Independent, uninstrumented Qt lifecycle diagnostic (no product changes)."""
import argparse,ctypes,gc,json,os,sys,time,weakref
from ctypes import wintypes
from pathlib import Path
base=Path(os.environ["GV_BENCH_ROOT"]).resolve()
assert (base/".gv-benchmark-root").read_text().strip()=="git-visualizer-benchmark-v1"
assert Path(os.environ["HOME"]).resolve().is_relative_to(base)
src=Path(os.environ["GV_BENCH_SOURCE"]).resolve()
sys.path.insert(0,str(src))
import git_visualizer.main as appmain
assert Path(appmain.__file__).resolve().is_relative_to(src)
from PySide6.QtCore import QSettings,QCoreApplication,QEvent
from PySide6.QtWidgets import QApplication,QFileDialog,QMessageBox
from git_visualizer.presentation.settings import AppSettings
from shiboken6 import isValid
parser=argparse.ArgumentParser()
parser.add_argument("--mode",choices=("shell","tab"),required=True)
args=parser.parse_args()
out=base/"reports"/f"lifecycle-uninstrumented-{args.mode}.json"
assert not out.exists()
app=QApplication([])
app.setOrganizationName("BenchLifecycle");app.setApplicationName("BenchLifecycle")
settings=AppSettings(QSettings(str(base/"temp"/f"unprofiled-{args.mode}.ini"),QSettings.Format.IniFormat))
settings.set_history_limit(1000)
settings.set_auto_refresh_enabled(True)
QFileDialog.getExistingDirectory=lambda *a,**kw:str(base/"fixtures/S")
QMessageBox.question=lambda *a,**kw:QMessageBox.StandardButton.Yes
k=ctypes.WinDLL("kernel32",use_last_error=True)
ps=ctypes.WinDLL("psapi",use_last_error=True)
k.GetCurrentProcess.restype=wintypes.HANDLE
k.GetProcessHandleCount.argtypes=[wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)];k.GetProcessHandleCount.restype=wintypes.BOOL
class PMC(ctypes.Structure):
    _fields_=[("cb",wintypes.DWORD),("PageFaultCount",wintypes.DWORD)]+[(s,ctypes.c_size_t) for s in ("PeakWorkingSetSize","WorkingSetSize","QuotaPeakPagedPoolUsage","QuotaPagedPoolUsage","QuotaPeakNonPagedPoolUsage","QuotaNonPagedPoolUsage","PagefileUsage","PeakPagefileUsage","PrivateUsage")]
ps.GetProcessMemoryInfo.argtypes=[wintypes.HANDLE,ctypes.POINTER(PMC),wintypes.DWORD];ps.GetProcessMemoryInfo.restype=wintypes.BOOL
class TE(ctypes.Structure):
    _fields_=[("dwSize",wintypes.DWORD),("cntUsage",wintypes.DWORD),("th32ThreadID",wintypes.DWORD),("th32OwnerProcessID",wintypes.DWORD),("tpBasePri",wintypes.LONG),("tpDeltaPri",wintypes.LONG),("dwFlags",wintypes.DWORD)]
k.CreateToolhelp32Snapshot.argtypes=[wintypes.DWORD,wintypes.DWORD];k.CreateToolhelp32Snapshot.restype=wintypes.HANDLE
for api in (k.Thread32First,k.Thread32Next):api.argtypes=[wintypes.HANDLE,ctypes.POINTER(TE)];api.restype=wintypes.BOOL
k.CloseHandle.argtypes=[wintypes.HANDLE];k.CloseHandle.restype=wintypes.BOOL
refs=[]
def threads():
    h=k.CreateToolhelp32Snapshot(4,0)
    if h==ctypes.c_void_p(-1).value:raise OSError(ctypes.get_last_error())
    count=0
    try:
        e=TE();e.dwSize=ctypes.sizeof(e)
        ok=k.Thread32First(h,ctypes.byref(e))
        while ok:
            count+=int(e.th32OwnerProcessID==os.getpid())
            ok=k.Thread32Next(h,ctypes.byref(e))
    finally:k.CloseHandle(h)
    return count
def wait(predicate,timeout=60):
    deadline=time.perf_counter()+timeout
    while not predicate():
        if time.perf_counter()>deadline:raise TimeoutError("lifecycle readiness")
        app.processEvents();time.sleep(.005)
    app.processEvents()
def drain():
    for _ in range(3):
        QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete);app.processEvents();gc.collect()
def sample():
    drain()
    h=k.GetCurrentProcess();n=wintypes.DWORD();mem=PMC();mem.cb=ctypes.sizeof(mem)
    assert k.GetProcessHandleCount(h,ctypes.byref(n)) and ps.GetProcessMemoryInfo(h,ctypes.byref(mem),mem.cb)
    counts={}
    for role,ref in refs:
        obj=ref()
        if obj is not None:
            counts[role]=counts.get(role,0)+1
            if isValid(obj):counts[role+"_valid"]=counts.get(role+"_valid",0)+1
    return dict(handles=n.value,threads=threads(),working_set_bytes=mem.WorkingSetSize,private_bytes=mem.PrivateUsage,
                top_level_windows=len(app.topLevelWidgets()),retired_wrappers=counts)
def new_shell():
    w=appmain.build_main_window(settings)
    w._confirm=lambda *a:True
    w.resize(1280,800);w.show();w.activateWindow()
    wait(lambda:w.active_pane.start_screen.open_button.isEnabled() and not w.runner.active_tasks())
    return w
def open_s(w):
    w.active_pane.start_screen.open_button.click()
    wait(lambda:w.tab_count==1 and w.active_pane.controller.workspace is not None and
         w.active_pane.workspace_page.graph_view.commit_count==3 and
         not w.active_pane.workspace_page.graph_view.is_building and not w.runner.active_tasks())
    return w.active_pane
def close_shell(w):
    w.close();wait(lambda:not w.isVisible() and not w.runner.active_tasks())
    refs.append(("shell",weakref.ref(w)));refs.append(("runner",weakref.ref(w.runner)))
    w.deleteLater();drain()
start=time.perf_counter();samples=[];w=None
if args.mode=="tab":w=new_shell()
try:
    for i in range(27):
        if args.mode=="shell":w=new_shell()
        pane=open_s(w)
        refs.append(("pane",weakref.ref(pane)))
        if args.mode=="shell":
            close_shell(w);del w
            w=None
        else:
            w.tab_bar.tabCloseRequested.emit(0)
            wait(lambda:w.tab_count==0 and not w.runner.active_tasks() and not w._retired)
        del pane
        samples.append(sample())
        print(i,samples[-1],flush=True)
    idle_start=time.perf_counter()
    while time.perf_counter()-idle_start<35:
        app.processEvents();time.sleep(.05)
    idle=sample()
    print("IDLE",idle,flush=True)
finally:
    if w is not None:
        close_shell(w);del w
result={"mode":args.mode,"calibration":samples[:3],"samples":samples[3:],"idle_35s":idle,"wall_seconds":round(time.perf_counter()-start,3)}
out.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
