"""Generate deterministic, isolated Git Visualizer benchmark fixtures (decision 132)."""
from pathlib import Path
import hashlib,json,os,random,shutil,subprocess,time

BASE=Path(os.environ["GV_BENCH_ROOT"]).resolve()
ROOT=(BASE/"fixtures").resolve()
assert ROOT.parent==BASE and ROOT.name=="fixtures"
assert (BASE/".gv-benchmark-root").read_text().strip()=="git-visualizer-benchmark-v1"
assert not any(ROOT.iterdir()), "Fixtures already exist: use a new dedicated root"
GIT=Path(os.environ["GV_BENCH_CURRENT_GIT"]).resolve()
assert GIT.is_file()
OLD=Path(os.environ["GV_BENCH_OLD_GIT"]).resolve()
assert OLD.is_file()
ENV={k:v for k,v in os.environ.items() if not k.startswith("GIT_")}
ENV.update(HOME=str(BASE/"home"),USERPROFILE=str(BASE/"home"),APPDATA=str(BASE/"home/AppData/Roaming"),LOCALAPPDATA=str(BASE/"home/AppData/Local"),TEMP=str(BASE/"temp"),TMP=str(BASE/"temp"),LC_ALL="C",GIT_TERMINAL_PROMPT="0",GIT_CONFIG_NOSYSTEM="1",GIT_OPTIONAL_LOCKS="0",GIT_ALLOW_PROTOCOL="file",GIT_CONFIG_GLOBAL=str(BASE/"home/.gitconfig"),GIT_AUTHOR_DATE="1700000000 +0000",GIT_COMMITTER_DATE="1700000000 +0000")
START=time.perf_counter()
MAX_BYTES=5*1024**3
CREATE_NO_WINDOW=getattr(subprocess,"CREATE_NO_WINDOW",0)
def git(path,*args,old=False,input=None,stdin=None,timeout=120):
    assert Path(path).resolve().is_relative_to(ROOT)
    if time.perf_counter()-START>1800: raise TimeoutError("fixture generation cap reached")
    r=subprocess.run([str(OLD if old else GIT),*args],cwd=path,env=ENV,input=input,stdin=stdin,
                     stdout=subprocess.PIPE,stderr=subprocess.PIPE,timeout=timeout,creationflags=CREATE_NO_WINDOW)
    if r.returncode: raise RuntimeError(f"{args[0]} rc={r.returncode}: {r.stderr[:500]!r}")
    return r.stdout
def size(root):
    return sum(p.stat().st_size for p in root.rglob("*") if p.is_file() and not p.is_symlink())
def setup(name,n,files,refs,merges,tags):
    start=time.perf_counter()
    p=ROOT/name; p.mkdir()
    git(p,"init","-q")
    git(p,"symbolic-ref","HEAD","refs/heads/main")
    git(p,"config","user.name","Synthetic Fixture")
    git(p,"config","user.email","fixture@example.invalid")
    git(p,"config","core.autocrlf","false")
    git(p,"config","commit.gpgsign","false")
    if n==3:
        paths=["one.txt","two.txt","three.txt"]
        files=len(paths)
    else:
        paths=["files/rename-old.txt","files/тест [a].txt","files/binary.bin"]+[f"d{i//100:03d}/f{i:05d}.txt" for i in range(files-3)]
    stream=ROOT/f"{name}.import"
    rnd=random.Random(100090)
    def line(s): f.write(s.encode("utf-8")+b"\n")
    def data(b):line("data "+str(len(b)));f.write(b+b"\n")
    def put(path,content):
        line("M 100644 inline "+json.dumps(path,ensure_ascii=False)); data(content)
    def emit(mark,ref,parents,changes,kind="line"):
        line("commit "+ref);line(f"mark :{mark}")
        line(f"author Synthetic Fixture <fixture@example.invalid> {1700000000+mark} +0000")
        line(f"committer Synthetic Fixture <fixture@example.invalid> {1700000000+mark} +0000")
        data((f"fixture {mark:05d} {kind}"+(" bench-needle" if mark%50==0 else "")+"\n").encode())
        if parents: line(f"from :{parents[0]}")
        if len(parents)==2: line(f"merge :{parents[1]}")
        for path,content in changes:
            if content is None: line("D "+json.dumps(path,ensure_ascii=False))
            else: put(path,content)
        line("")
    def changed(mark,index=None):
        idx=(rnd.randrange(3,files) if n!=3 else (mark-1)%files) if index is None else index
        return paths[idx],f"synthetic {mark:05d} file {idx:05d}\n".encode()
    with stream.open("wb") as f:
        initial=[(path,(b"\0"+b"binary"*4096) if path.endswith(".bin") else f"root {i:05d}\n".encode()) for i,path in enumerate(paths)]
        emit(1,"refs/heads/main",(),initial,"root")
        last=1; mark=2
        normal=n-1-3*merges
        each,extra=divmod(normal,merges+1)
        for seg in range(merges+1):
            for _ in range(each+(1 if seg<extra else 0)):
                if mark==2 and n!=3:
                    emit(mark,"refs/heads/main",(last,),[(paths[0],None),("files/rename-new.txt",initial[0][1])],"rename")
                    paths[0]="files/rename-new.txt"
                else:
                    emit(mark,"refs/heads/main",(last,),[changed(mark)])
                last=mark;mark+=1
            if seg<merges:
                base=last
                a=changed(mark,3+(seg*2)%(files-3))
                emit(mark,"refs/heads/main",(base,),[a],"main")
                first=mark;mark+=1
                b=changed(mark,3+(seg*2+1)%(files-3))
                emit(mark,"refs/heads/audit-side",(base,),[b],"side")
                side=mark;mark+=1
                emit(mark,"refs/heads/main",(first,side),[b],"merge")
                last=mark;mark+=1
        assert mark==n+1 and last==n
        line("done")
    assert stream.stat().st_size <= 100*1024**2
    t=time.perf_counter()
    with stream.open("rb") as f: git(p,"fast-import","--quiet",stdin=f,timeout=900)
    imp=time.perf_counter()-t
    if merges: git(p,"update-ref","-d","refs/heads/audit-side")
    oids=git(p,"rev-list","--reverse","--topo-order","HEAD").decode().splitlines(); assert len(oids)==n
    lines=[]
    if refs>1:
        for i in range(refs-1):
            if name=="L" and i<2: ref=f"refs/heads/audit-linked-{i}"; oid=oids[-1]
            else:
                ref=f"refs/heads/b{i:03d}" if i%2==0 else f"refs/remotes/origin/b{i:03d}"
                oid=oids[(i*7919)%len(oids)]
            lines.append(f"create {ref} {oid}")
    for i in range(tags):
        lines.append(f"create refs/tags/audit-{i:03d} {oids[(i*499)%len(oids)]}")
    if lines: git(p,"update-ref","--stdin",input=("\n".join(lines)+"\n").encode())
    git(p,"read-tree","HEAD");git(p,"checkout-index","-a",timeout=300)
    # Mandatory checks are independent of timing and use exact old/current native output.
    results={}
    for old in (False,True):
        version=git(p,"--version",old=old).decode().strip()
        head=git(p,"rev-parse","HEAD",old=old).decode().strip()
        count=int(git(p,"rev-list","--count","--branches","--remotes",old=old))
        m=int(git(p,"rev-list","--count","--merges","HEAD",old=old))
        rr=git(p,"for-each-ref","--format=%(refname)","refs/heads","refs/remotes",old=old).splitlines()
        tt=git(p,"for-each-ref","--format=%(refname)","refs/tags",old=old).splitlines()
        ff=git(p,"ls-files","-z",old=old).count(b"\0")
        status=git(p,"status","--porcelain=v1","-z","--untracked-files=all",old=old)
        needle=int(git(p,"rev-list","--count","--grep=bench-needle","HEAD",old=old))
        diff=git(p,"diff","--name-status","-z","HEAD^","HEAD",old=old) if n>1 else b""
        assert count==n and m==merges and len(rr)==refs and len(tt)==tags and ff==files and status==b""
        if n>3: assert needle>=100 and diff
        results["old" if old else "current"]={"version":version,"head":head,"commits":count,"merges":m,"refs":len(rr),"tags":len(tt),"files":ff,"needle":needle,"diff":diff.decode("utf-8").split("\0"),"clean":True}
    assert results["old"]["head"]==results["current"]["head"]
    record={"name":name,"seed":100090,"import_bytes":stream.stat().st_size,"import_seconds":round(imp,3),"size_bytes":size(p),"seconds":round(time.perf_counter()-start,3),"records":results,
            "root_oid":oids[0],"last_oid":oids[-1],"middle_oid":oids[1] if n==3 else oids[n//2],"previous_oid":git(p,"rev-parse","HEAD^").decode().strip()}
    stream.unlink()
    if name in ("M","L"):
        bare=ROOT/f"{name}-bare.git"
        git(ROOT,"clone","--bare","--no-hardlinks","--",str(p),str(bare),timeout=300)
        record["bare_bytes"]=size(bare)
        git(p,"config","remote.origin.url",str(bare))
        git(p,"config","remote.origin.fetch","+refs/heads/*:refs/remotes/origin/*")
        start_pair=2 if name=="L" else 0
        for i in range(start_pair,start_pair+2*(10 if name=="M" else 50),2):
            git(p,"config",f"branch.b{i:03d}.remote","origin")
            git(p,"config",f"branch.b{i:03d}.merge",f"refs/heads/b{i+1:03d}")
        record["tracking_pairs"]=10 if name=="M" else 50
    record["oracles"]={}
    for old in (False,True):
        v="old" if old else "current"
        graph=git(p,"log","--branches","--remotes","--tags","HEAD","--topo-order","--max-count=1000","--format=%H","--",old=old).decode().splitlines()
        search=git(p,"log","--branches","--remotes","--tags","HEAD","--topo-order","--grep=bench-needle","--fixed-strings","--regexp-ignore-case","--max-count=100","--format=%H","--",old=old).decode().splitlines()
        refs=git(p,"for-each-ref","--format=%(refname)%00%(objectname)","refs/heads","refs/remotes",old=old).decode().splitlines()
        tags=git(p,"for-each-ref","--format=%(refname)%00%(objectname)","refs/tags",old=old).decode().splitlines()
        tracking=git(p,"for-each-ref","--format=%(refname)%00%(upstream)%00%(upstream:track)","refs/heads",old=old).decode().splitlines()
        assert sum(bool(row.split("\0")[1]) for row in tracking)==record.get("tracking_pairs",0)
        diffpath=record["records"][v]["diff"][1]
        diff=git(p,"-c","core.quotePath=false","-c","diff.relative=false","--literal-pathspecs","diff","--no-ext-diff","--no-color","--no-textconv","--src-prefix=a/","--dst-prefix=b/","--submodule=short","--output-indicator-new=+","--output-indicator-old=-","--output-indicator-context= ","HEAD^","HEAD","--",diffpath,old=old)
        assert len(graph)==min(n,1000) and len(search)==min(n//50,100)
        record["oracles"][v]={"graph":graph,"search":search,"refs":refs,"tags":tags,"tracking":tracking,"diff_sha256":hashlib.sha256(diff).hexdigest(),"diff_text":diff.decode("utf-8")}

    if name=="L":
        t=time.perf_counter()
        a=ROOT/"L-linked-0"; b=ROOT/"L-linked-1"
        git(p,"worktree","add","--",str(a),"audit-linked-0",timeout=300)
        git(p,"worktree","add","--",str(b),"audit-linked-1",timeout=300)
        chosen=paths[3:123]
        for j,path in enumerate(chosen): (b/path).write_bytes(f"dirty {j}\n".encode())
        git(b,"add","--",*chosen[100:])
        dirty=git(b,"status","--porcelain=v1","-z","--untracked-files=all")
        rows=[x[:2].decode() for x in dirty.split(b"\0") if x]
        assert rows.count(" M")==100 and rows.count("M ")==20
        assert git(p,"status","--porcelain=v1","-z")==b"" and git(a,"status","--porcelain=v1","-z")==b""
        record["linked"]={"count":2,"dirty":{"unstaged":100,"staged":20},"seconds":round(time.perf_counter()-t,3),"common_plus_worktrees_bytes":size(p)+size(a)+size(b)}
    return record
assert shutil.disk_usage(ROOT).free>=10*1024**3
records=[]
for cfg in [("S",3,3,1,0,0),("M",10000,2000,50,50,0),("L",50000,10000,250,200,100)]:
    result=setup(*cfg);records.append(result)
    print(json.dumps({k:v for k,v in result.items() if k!="oracles"},ensure_ascii=False),flush=True)
    total=size(ROOT)
    assert total < 5*1024**3, total
def simple(name):
    p=ROOT/name; p.mkdir()
    git(p,"init","-q");git(p,"symbolic-ref","HEAD","refs/heads/main")
    for k,v in (("user.name","Synthetic Fixture"),("user.email","fixture@example.invalid"),("core.autocrlf","false"),("commit.gpgsign","false")):git(p,"config",k,v)
    (p/"file.txt").write_bytes(b"fixture\n");git(p,"add","--","file.txt");git(p,"commit","-qm","fixture")
    return p
parent=simple("S-submodule");child=parent/"module [a]"
git(parent,"-c","protocol.file.allow=always","submodule","add","--",str(ROOT/"S"),"module [a]")
git(parent,"commit","-qm","pinned module")
target=git(child,"rev-parse","HEAD").decode().strip()
older=git(child,"rev-parse","HEAD^").decode().strip()
git(child,"checkout","--detach",older)
lfs=simple("S-lfs")
payload=b"synthetic LFS sample\0"*1000
oid=hashlib.sha256(payload).hexdigest()
raw=(f"version https://git-lfs.github.com/spec/v1\noid sha256:{oid}\nsize {len(payload)}\n").encode()
(lfs/".gitattributes").write_bytes(b"*.bin filter=lfs\n")
(lfs/"a[b].bin").write_bytes(raw)
git(lfs,"add","--",".");git(lfs,"commit","-qm","pointer")
cache=lfs/".git"/"lfs"/"objects"/oid[:2]/oid[2:4]/oid
cache.parent.mkdir(parents=True);cache.write_bytes(payload)
small={"submodule":{"target":target,"older":older,"parent_head":git(parent,"rev-parse","HEAD").decode().strip(),"parent_index_sha256":hashlib.sha256((parent/".git/index").read_bytes()).hexdigest()},"lfs":{"oid":oid,"payload_size":len(payload),"pointer_sha256":hashlib.sha256(raw).hexdigest(),"head":git(lfs,"rev-parse","HEAD").decode().strip()}}
for old in (False,True):
    assert git(child,"rev-parse","HEAD",old=old).decode().strip()==older
    assert target.encode() in git(parent,"ls-files","--stage","-z",old=old)
    assert git(lfs,"status","--porcelain=v1","-z",old=old)==b""
assert size(ROOT)<=MAX_BYTES
(BASE/"reports"/"fixtures.json").write_text(json.dumps({"fixtures":records,"small":small,"generation_seconds":round(time.perf_counter()-START,3),"fixture_bytes":size(ROOT)},ensure_ascii=False,indent=2),encoding="utf-8")

print("FIXTURES_BYTES",size(ROOT),flush=True)
