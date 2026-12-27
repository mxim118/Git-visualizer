"""Run benchmark processes sequentially, with isolated environment and explicit Git."""
import argparse, hashlib, json, os, shutil, subprocess, sys, time
from pathlib import Path
from statistics import median

def nearest_rank(values, percentile=.95):
    from math import ceil
    if not values: raise ValueError("empty series")
    if not 0 < percentile <= 1: raise ValueError("percentile")
    ordered=sorted(values)
    return ordered[ceil(len(ordered)*percentile)-1]

def stats(values):
    if not values: return None
    return {"n":len(values),"median_ms":round(median(values),2),"p95_ms":round(nearest_rank(values),2),
            "min_ms":round(min(values),2),"max_ms":round(max(values),2),"raw_ms":values}

def benchmark_environment(root,source,sha,git):
    assert (root/".gv-benchmark-root").read_text().strip()=="git-visualizer-benchmark-v1"
    assert source.is_dir() and source.name=="src"
    exe=Path(os.environ["GV_BENCH_CURRENT_GIT"] if git=="current" else os.environ["GV_BENCH_OLD_GIT"]).resolve()
    assert exe.is_file()
    env={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
    env.update(GV_BENCH_ROOT=str(root),GV_BENCH_SOURCE=str(source),GV_BENCH_SHA=sha,LC_ALL="C",GIT_CONFIG_NOSYSTEM="1",
               GIT_CONFIG_GLOBAL=str(root/"home/.gitconfig"),GIT_TERMINAL_PROMPT="0",QT_QPA_PLATFORM="offscreen",
               PYTHONUTF8="1",PYTHONDONTWRITEBYTECODE="1",PYTHONPATH=str(source),HOME=str(root/"home"),
               USERPROFILE=str(root/"home"),APPDATA=str(root/"home/AppData/Roaming"),LOCALAPPDATA=str(root/"home/AppData/Local"),
               TEMP=str(root/"temp"),TMP=str(root/"temp"),XDG_CONFIG_HOME=str(root/"qsettings"),XDG_CACHE_HOME=str(root/"cache"),
               PATH=str(exe.parent)+os.pathsep+os.environ.get("PATH",""))
    return env

def verify_export(source,sha):
    """Match exported source bytes against the exact Git commit/tree, not a label."""
    repo=Path(__file__).resolve().parents[2]
    exe=str(Path(os.environ["GV_BENCH_CURRENT_GIT"]).resolve())
    data=subprocess.check_output([exe,"-C",str(repo),"ls-tree","-r","-z",sha,"--","src"])
    seen=set();python_crlf=0
    for entry in data.split(bytes([0])):
        if not entry:continue
        header,raw_path=entry.split(bytes([9]),1)
        mode,kind,oid=header.decode("ascii").split()
        if kind!="blob" or mode=="120000":raise RuntimeError("Unexpected product source object")
        rel=Path(raw_path.decode("utf-8")).relative_to("src")
        p=(source/rel).resolve()
        if not p.is_relative_to(source) or not p.is_file():raise RuntimeError("Source export mismatch")
        b=p.read_bytes()
        digest=hashlib.sha1(b"blob "+str(len(b)).encode("ascii")+bytes([0])+b).hexdigest()
        if digest!=oid:
            # Git archive may apply the checkout EOL rule (core.autocrlf).
            # Only canonical CRLF->LF for UTF-8 Python text is equivalent.
            if rel.suffix!=".py" or bytes([0]) in b:raise RuntimeError("Non-text source differs from tree")
            b.decode("utf-8")
            canonical=b.replace(bytes([13,10]),bytes([10]))
            if hashlib.sha1(b"blob "+str(len(canonical)).encode("ascii")+bytes([0])+canonical).hexdigest()!=oid:
                raise RuntimeError("Source bytes do not match exact commit/tree; export source from Git")
            python_crlf+=1
        seen.add(rel.as_posix())
    if not seen or any(p.relative_to(source).as_posix() not in seen for p in source.rglob("*.py")):
        raise RuntimeError("Unexpected/missing source files")
    return dict(raw_exact=len(seen)-python_crlf,python_crlf_canonical=python_crlf)


def run_process(root,source,sha,variant,run_id,extra):
    env=benchmark_environment(root,source,sha,variant)
    child=[sys.executable,"-X","utf8","-B",str(Path(__file__).with_name("qt_routes.py")),"--git",variant,"--run-id",run_id,*extra]
    started=time.perf_counter();ready=None
    log=root/"reports"/f"{run_id}.log"
    assert not log.exists()
    with log.open("w",encoding="utf-8") as file, subprocess.Popen(child,env=env,stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace",bufsize=1) as proc:
        for line in proc.stdout:
            file.write(line);file.flush()
            if line.strip()=="COLD_READY":ready=time.perf_counter()-started
            if line.startswith(("{","ITERATION_COMPLETE","COLD_READY","LIFECYCLE","ORACLE FAILURE")):
                print(run_id,line.rstrip(),flush=True)
        status=proc.wait()
    meta={"run":run_id,"variant":variant,"source":sha,"exit_code":status,"wall_seconds":round(time.perf_counter()-started,3),
          "launch_to_cold_ready_ms":round(ready*1000,2) if ready is not None else None}
    with (root/"reports"/"runs.jsonl").open("a",encoding="utf-8") as f:f.write(json.dumps(meta)+"\n")
    print("PROCESS_COMPLETE",meta,flush=True)
    if status:raise RuntimeError(f"{run_id} failed with {status}")

def pair_series(root,pair,variant,prefix,hot):
    """Two persistent Qt runtimes; only one executes a suite at a time."""
    peers={}
    start=time.perf_counter()
    def read_until(peer,marker):
        for line in peer["proc"].stdout:
            peer["log"].write(line);peer["log"].flush()
            if line.startswith(("{","ITERATION_COMPLETE","ORACLE FAILURE")):
                print(peer["id"],line.rstrip(),flush=True)
            if marker is not None and line.strip()==marker:return
        status=peer["proc"].wait()
        if marker is not None or status:raise RuntimeError(f'{peer["id"]} stopped before {marker}, rc={status}')
    try:
        for name,src,sha in pair:
            run_id=f"{prefix}-{name}-{variant}-matched"
            log_path=root/"reports"/f"{run_id}.log"
            assert not log_path.exists()
            log=log_path.open("w",encoding="utf-8")
            env=benchmark_environment(root,src,sha,variant)
            cmd=[sys.executable,"-X","utf8","-B",str(Path(__file__).with_name("qt_routes.py")),
                 "--git",variant,"--run-id",run_id,"--hot",str(hot),"--coordinated"]
            try:
                proc=subprocess.Popen(cmd,env=env,stdin=subprocess.PIPE,stdout=subprocess.PIPE,
                                      stderr=subprocess.STDOUT,text=True,encoding="utf-8",errors="replace",bufsize=1)
            except BaseException:log.close();raise
            peer={"id":run_id,"sha":sha,"proc":proc,"log":log,"active":[],"start":time.perf_counter()}
            peers[name]=peer
            read_until(peer,"READY_REP 0")
        for rep in range(hot+1):
            order=list(peers) if rep%2==0 else list(reversed(peers))
            for name in order:
                peer=peers[name];t=time.perf_counter()
                peer["proc"].stdin.write("GO\n");peer["proc"].stdin.flush()
                read_until(peer,f"READY_REP {rep+1}" if rep<hot else None)
                peer["active"].append(round(time.perf_counter()-t,3))
        # Child wall includes idle peer periods, never sum both as unique wall.
        for peer in peers.values():
            meta={"run":peer["id"],"variant":variant,"source":peer["sha"],"exit_code":peer["proc"].returncode,
                  "wall_seconds_including_idle":round(time.perf_counter()-peer["start"],3),
                  "active_seconds_by_rep":peer["active"]}
            with (root/"reports"/"runs.jsonl").open("a",encoding="utf-8") as f:f.write(json.dumps(meta)+"\n")
            print("PAIR_COMPLETE",meta,flush=True)
    finally:
        for peer in peers.values():
            proc=peer["proc"]
            if proc.poll() is None:
                # A peer can only be idle at READY_REP; close own handshake input.
                try:proc.stdin.close()
                except OSError:pass
                try:proc.wait(timeout=10)
                except subprocess.TimeoutExpired:proc.terminate();proc.wait(timeout=10)
            if proc.stdin and not proc.stdin.closed:proc.stdin.close()
            peer["log"].close()
    print("PAIR_SERIES_WALL_SECONDS",round(time.perf_counter()-start,3),flush=True)


def main():
    parser=argparse.ArgumentParser()
    parser.add_argument("--root",type=Path,required=True)
    parser.add_argument("--source",type=Path,required=True)
    parser.add_argument("--sha",required=True)
    parser.add_argument("--prefix",required=True)
    parser.add_argument("--part",choices=("all","hot","cold","old","lifecycle"),default="all")
    parser.add_argument("--candidate-source",type=Path)
    parser.add_argument("--candidate-sha")
    args=parser.parse_args()
    root=args.root.resolve();source=args.source.resolve()
    print("SOURCE_BLOBS_VERIFIED",verify_export(source,args.sha),flush=True)
    if args.candidate_source:
        if not args.candidate_sha:parser.error("--candidate-sha required for candidate")
        print("CANDIDATE_BLOBS_VERIFIED",verify_export(args.candidate_source.resolve(),args.candidate_sha),flush=True)
    start=time.perf_counter()
    if args.candidate_source:
        # Match the single warmup and persistent hot runtime on each side.
        assert args.candidate_sha
        pair=[("a",source,args.sha),("b",args.candidate_source.resolve(),args.candidate_sha)]
        pair_series(root,pair,"current",args.prefix,10)
        pair_series(root,pair,"old",args.prefix,3)
        for trial in range(3):
            for name,src,sha in pair if trial%2==0 else reversed(pair):
                for scope in ("L","L-linked-0"):
                    run_process(root,src,sha,"current",f"{args.prefix}-{name}-cold-{scope}-{trial}",["--cold",scope])
        for name,src,sha in pair:
            run_process(root,src,sha,"current",f"{args.prefix}-{name}-lifecycle",["--lifecycle"])
    else:
        if args.part in ("all","hot"):run_process(root,source,args.sha,"current",f"{args.prefix}-current",["--hot","10"])
        if args.part in ("all","old"):run_process(root,source,args.sha,"old",f"{args.prefix}-old",["--hot","3"])
        if args.part in ("all","cold"):
            for trial in range(3):
                for scope in ("L","L-linked-0"):
                    run_process(root,source,args.sha,"current",f"{args.prefix}-cold-{scope}-{trial}",["--cold",scope])
        if args.part in ("all","lifecycle"):run_process(root,source,args.sha,"current",f"{args.prefix}-lifecycle",["--lifecycle"])
    print("SERIES_SECONDS",round(time.perf_counter()-start,3),flush=True)

if __name__=="__main__":
    main()
