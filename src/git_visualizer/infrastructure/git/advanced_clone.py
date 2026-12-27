"""Extended Clone only: one explicit transport, one proven local checkout.

No changes to ReplaySafety. Before the new tree is populated, only metadata
and bounded object proofs are read. The new directory is exclusively created,
and its ancestors and key metadata stay held through the native phases.
"""
from collections import deque
from contextlib import ExitStack
from dataclasses import dataclass
import os
from pathlib import Path
import re
import stat
from tempfile import TemporaryDirectory
from time import monotonic

from git_visualizer.domain.models.clone import (
    CloneCheckout, CloneRefusal, CloneScope, CloneSummary, CloneTarget, validate_options,
)
from .git_errors import GitLocalReadUnavailable
from .local_refresh_reader import records
from .protected_file import _handle, _pinned
from .replay_receipt import _check_path
from .replay_safety import local_environment, validate_path
from .repository_location import read_location
from .worktrees import _chain, _path_key, _read_file, _stamp

LIMIT = 16 * 1024 * 1024
MAX_PATHS = 10000
MAX_META = 200000
OID = re.compile(rb"[0-9a-f]{40}\Z")
# These are the only installed LFS filter definitions that may be bypassed.
# Exact command-local overrides do not invoke even the trusted LFS client.
_LFS = {
    "filter.lfs.clean": {b"git-lfs clean -- %f"},
    "filter.lfs.smudge": {b"git-lfs smudge -- %f", b"git-lfs smudge --skip -- %f"},
    "filter.lfs.process": {b"git-lfs filter-process", b"git-lfs filter-process --skip"},
    "filter.lfs.required": {b"true", b"false"},
}
_CONVERSION = {
    "core.autocrlf": {b"true", b"false", b"input"},
    "core.eol": {b"lf", b"crlf", b"native"},
    "core.safecrlf": {b"true", b"false", b"warn"},
}
_FALSE_ONLY = {"core.fsmonitor", "core.sparsecheckout", "core.sparsecheckoutcone",
               "core.splitindex", "index.sparse", "log.showsignature", "commit.gpgsign"}
_BAD_KEYS = {"core.hookspath", "core.worktree", "core.attributesfile", "core.alternaterefscommand",
             "core.alternaterefsprefixes", "core.sshcommand", "core.gitproxy",
             "core.pager", "diff.external", "init.templatedir", "gc.recentobjectshook",
             "uploadpack.packobjectshook", "core.repositoryformatversion"}
_LFS_SKIP = ("filter.lfs.clean=", "filter.lfs.smudge=", "filter.lfs.process=", "filter.lfs.required=false")
_LOCAL = ("submodule.recurse=false", "gc.auto=0", "maintenance.auto=false", "core.protectNTFS=true")


def refuse(reason):
    raise CloneRefusal(reason)


def args_for_clone(source, target, options, *, local):
    options = validate_options(options)
    if not options.advanced:
        refuse("clone_options")
    result = ["clone", "--progress"]
    if options.branch is not None:
        result.extend(("--branch", options.branch))
    if options.depth is not None:
        result.extend(("--depth", str(options.depth)))
    if options.scope is CloneScope.SINGLE:
        result.append("--single-branch")
    elif options.scope is CloneScope.ALL:
        result.append("--no-single-branch")
    # Also use the explicit file transport for a full local advanced clone:
    # independent object storage, never the default local hardlink shortcut.
    if local:
        result.append("--no-local")
    return [*result, "--no-checkout", "--template=", "--no-recurse-submodules", "--", source, str(target)]


def _prefix(values):
    return [word for value in values for word in ("-c", value)]


def _scalar(raw):
    if not raw.endswith(b"\n") or b"\n" in raw[:-1] or b"\0" in raw:
        refuse("clone_proof")
    return raw[:-1].removesuffix(b"\r")


def _oid(raw):
    if not OID.fullmatch(raw):
        refuse("clone_objects")
    return raw.decode("ascii")


def _attributes(data):
    """Conservative raw proof of every candidate attributes blob.

    Inspect *all* attributes, not only the path currently selected. A filter
    may be introduced by a macro or nested file. Quoted/escaped attribute
    tokens and exotic encodings fail closed, not a bespoke Git parser.
    """
    if len(data) > 65536 or b"\0" in data or b"\r" in data.replace(b"\r\n", b""):
        refuse("clone_attributes")
    active_lfs = False
    for line in data.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith(b"#"):
            continue
        if any(c < 32 and c != 9 for c in stripped):
            refuse("clone_attributes")
        # A quoted pattern can contain whitespace, but never trust a custom
        # macro/escaped attribute name that would obscure a filter token.
        if stripped.startswith(b'"'):
            match = re.match(rb'"(?:[^"\\]|\\[^\r\n])*"[ \t]+(.+)\Z', stripped)
            if not match:
                refuse("clone_attributes")
            attrs = match[1].split()
        else:
            fields = stripped.split()
            if len(fields) < 2:
                refuse("clone_attributes")
            attrs = fields[1:]
        for token in attrs:
            if b"\\" in token or b'"' in token:
                refuse("clone_attributes")
            name = token.lstrip(b"-!").split(b"=", 1)[0].lower()
            if name == b"working-tree-encoding":
                refuse("clone_attributes")
            if name == b"filter":
                if token == b"filter=lfs":
                    active_lfs = True
                elif token not in (b"-filter", b"!filter"):
                    refuse("clone_attributes")
    return active_lfs


def _tree(raw):
    result, aliases, folders = {}, {}, set()
    for row in records(raw):
        header, tab, path = row.partition(b"\t")
        fields = header.split(b" ")
        # A gitlink is an empty directory and an index OID, never a request
        # to initialize a child repository. Symlinks/special modes refuse.
        if not tab or len(fields) != 3 or (fields[0],fields[1]) not in (
                (b"100644",b"blob"),(b"100755",b"blob"),(b"160000",b"commit")):
            refuse("clone_objects")
        value = validate_path(path)
        parts = value.split("/")
        for i in range(1, len(parts)+1):
            partial = "/".join(parts[:i])
            if aliases.setdefault(partial.casefold(), partial) != partial:
                refuse("clone_objects")
            if i < len(parts):
                folders.add(partial)
        if value in result:
            refuse("clone_objects")
        result[value] = (fields[0], _oid(fields[2]))
        if len(result) > MAX_PATHS:
            refuse("clone_objects")
    if result.keys() & folders:
        refuse("clone_objects")
    return result, folders


def _depth_proof(rows, tips, boundaries, depth):
    graph = {}
    for line in rows.splitlines():
        parts = line.split()
        if not parts or len(graph) >= MAX_META:
            refuse("clone_depth")
        oid = _oid(parts[0])
        if oid in graph:
            refuse("clone_depth")
        graph[oid] = tuple(_oid(x) for x in parts[1:])
    queue = deque((oid, 1) for oid in dict.fromkeys(tips))
    distances = {}
    while queue:
        oid, distance = queue.popleft()
        if oid in distances:
            continue
        if oid not in graph or distance > depth:
            refuse("clone_depth")
        distances[oid] = distance
        queue.extend((parent, distance+1) for parent in graph[oid])
    if set(graph) != set(distances) or any(
            distances.get(oid) != depth or graph.get(oid) for oid in boundaries):
        refuse("clone_depth")


@dataclass(frozen=True)
class _Metadata:
    branch: str
    head: str
    refs: bytes
    shallow: bool
    summary: CloneSummary
    config: tuple
    tree: dict
    folders: set
    sizes: dict
    stamps: tuple


class _Bounded:
    def __init__(self, owner, env):
        self.owner, self.env = owner, env
    def run_bytes(self, args, **kw):
        kw["timeout"] = min(kw.get("timeout", 30), self.owner.remaining())
        kw["environment"] = self.env
        return self.owner.runner.run_bytes(args, **kw)


class AdvancedClone:
    def __init__(self, runner, plan, options, timeout):
        self.runner, self.plan = runner, plan
        self.options = validate_options(options)
        self.end = monotonic() + min(timeout, 600)
        try:
            self.local = local_environment()
        except GitLocalReadUnavailable:
            refuse('clone_config')

    def remaining(self):
        value = self.end - monotonic()
        if value <= 0:
            refuse("timeout")
        return value

    def raw(self, root, args, *, env=None, write=False, limit=LIMIT, check=True, stdin=None):
        result = self.runner.run_bytes(args, cwd=root, timeout=self.remaining(),
                                       max_bytes=limit, check=check, read_only=not write,
                                       stdin_data=stdin, environment=env or self.local)
        if not write and result.stderr and result.returncode == 0:
            refuse("clone_proof")
        return result

    def config_values(self, root, key, *, env=None):
        res = self.raw(root, ["config", "--no-includes", "--null", "--get-all", key],
                       env=env, check=False, limit=32768)
        if res.returncode == 1 and not res.stdout and not res.stderr:
            return ()
        if res.returncode or res.stderr:
            refuse("clone_config")
        return tuple(records(res.stdout))

    def config(self, root, *, env=None):
        names = records(self.raw(root, ["config", "--no-includes", "--null", "--name-only", "--list"],
                                 env=env, limit=1024**2).stdout)
        keys = set(v.decode("utf-8", "strict").lower() for v in names)
        values = {}
        for key in keys:
            if (key.startswith(("include.", "includeif.", "url.")) or
                    key.startswith("extensions.") and key != "extensions.objectformat" or
                    key.startswith("remote.") and key.endswith((".promisor", ".partialclonefilter", ".uploadpack")) or
                    key.startswith("merge.") and key.endswith(".driver") or
                    key in _BAD_KEYS - {"core.repositoryformatversion"}):
                refuse("clone_config")
            allowed = None
            if key.startswith("filter."):
                allowed = _LFS.get(key)
                if allowed is None:
                    refuse("clone_filter")
            elif key in _CONVERSION:
                allowed = _CONVERSION[key]
            elif key in _FALSE_ONLY:
                allowed = {b"false"}
            elif key == "extensions.objectformat":
                allowed = {b"sha1"}
            elif key == "core.repositoryformatversion":
                allowed = {b"0", b"1"}
            if allowed is not None:
                rows = self.config_values(root, key, env=env)
                if not rows or any(value not in allowed for value in rows):
                    refuse("clone_filter" if key.startswith("filter.") else "clone_config")
                values[key] = rows
        return tuple(sorted(values.items()))

    def conversion(self, proof):
        return tuple(f"{k}={v[-1].decode('ascii')}" for k,v in proof if k in _CONVERSION)

    def verify_external_attributes(self, root):
        # Both supported Windows distributions: the old MinGit executable
        # resolves to mingw64/libexec/git-core, modern to ucrt64/libexec.
        exp = Path(_scalar(self.raw(root, ["--exec-path"], limit=65536).stdout).decode("utf-8"))
        if not exp.is_absolute() or exp.name != "git-core" or exp.parent.name != "libexec":
            refuse("clone_attributes")
        system = (exp.parents[1]/"etc"/"gitattributes", exp.parents[2]/"etc"/"gitattributes")
        home = Path(os.environ.get("HOME") or Path.home())
        xdg = Path(os.environ.get("XDG_CONFIG_HOME") or home/".config")
        for p in set(system):
            try:
                raw,_ = _read_file(p,65536)
            except FileNotFoundError:
                continue
            if _attributes(raw) or any(row.strip() and not row.lstrip().startswith(b'#')
                    and (len(row.split())!=2 or row.split()[1]!=b'diff=astextplain') for row in raw.splitlines()):
                refuse("clone_attributes")
        # Private custom attribute files are never read. Any nonempty or
        # unverified one must be dealt with explicitly before this operation.
        for p in {xdg/"git"/"attributes",home/".config"/"git"/"attributes"}:
            try:
                attr = _check_path(p)
            except FileNotFoundError:
                continue
            if attr.st_size:
                refuse("clone_attributes")

    def ordinary_store(self, gitdir, *, source=False):
        _chain(gitdir)
        for folder in ("objects", "objects/info", "objects/pack", "refs"):
            _chain(gitdir/folder)
        for name in ("objects/info/alternates", "objects/info/http-alternates", "info/grafts",
                     "commondir", "gitdir", "worktrees", "config.worktree", "modules", "index.lock",
                     "HEAD.lock", "packed-refs.lock", "config.lock", "rebase-merge", "rebase-apply",
                     "sequencer", "MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD"):
            if os.path.lexists(gitdir/name):
                refuse("clone_objects")
        count=0
        # Scan without following any reparse point. Bound filesystem work.
        stack=[gitdir]
        while stack:
            folder=stack.pop()
            for item in folder.iterdir():
                self.remaining()
                count+=1
                if count>MAX_META:
                    refuse("clone_objects")
                if item.suffix==".promisor" or item.name.endswith(".lock"):
                    refuse("clone_objects")
                info=item.lstat()
                is_dir=stat.S_ISDIR(info.st_mode)
                if source and item.is_relative_to(gitdir/'objects') and not is_dir:
                    if (not stat.S_ISREG(info.st_mode) or getattr(info,'st_file_attributes',0) &
                            getattr(stat,'FILE_ATTRIBUTE_REPARSE_POINT',0)):
                        refuse('clone_objects')
                else:
                    _check_path(item,directory=is_dir)
                if is_dir:
                    stack.append(item)
        for p in (gitdir/"info"/"attributes",):
            try:
                if _check_path(p).st_size:
                    refuse("clone_attributes")
            except FileNotFoundError:
                pass
        try:
            if not source and any(not p.name.endswith(".sample") for p in (gitdir/"hooks").iterdir()):
                refuse("clone_config")
        except FileNotFoundError:
            pass

    def verify_source(self, source):
        # No recursion through external metadata during the explicitly local
        # file transport; ordinary bare and non-bare sources are permitted.
        root = Path(source)
        _chain(root)
        gitdir = root / ".git" if os.path.lexists(root / ".git") else root
        # Reject redirected gitfiles/metadata before letting Git discover
        # anything or load the source's local configuration.
        self.ordinary_store(gitdir, source=True)
        for file in ("HEAD","config"):
            _check_path(gitdir/file)
        self.config(root)
        bare = _scalar(self.raw(root,["rev-parse","--is-bare-repository"],limit=128).stdout)
        if bare != (b"true" if gitdir==root else b"false"):
            refuse("clone_objects")
        if bare==b"false" and _chain(Path(_scalar(self.raw(root,["rev-parse","--show-toplevel"]).stdout).decode("utf-8")))!=_chain(root):
            refuse("clone_objects")
        obj=Path(_scalar(self.raw(root,["rev-parse","--git-path","objects"]).stdout).decode("utf-8"))
        if _chain(root/obj)!=_chain(gitdir/"objects"):
            refuse("clone_objects")
        return gitdir

    def refs(self, root, env):
        raw = self.raw(root,["for-each-ref","--format=%(refname)%00%(objectname)%00%(symref)"],env=env).stdout
        result={}
        if raw and not raw.endswith(b"\n"):
            refuse("clone_refs")
        for line in raw.splitlines():
            row=line.split(b"\0")
            if len(row)!=3:
                refuse("clone_refs")
            name=row[0].decode("utf-8")
            value=(_oid(row[1]),row[2].decode("utf-8"))
            if not name.startswith("refs/") or name in result or len(result)>=MAX_META:
                refuse("clone_refs")
            result[name]=value
        return raw,result

    def proof(self, owned, *, empty, env):
        root=self.plan.path; gitdir=root/".git"
        if _chain(root)!=owned or _chain(root.parent)!=self.plan.parent:
            refuse("clone_stale")
        location=read_location(_Bounded(self,env),root)
        if location.worktree!=owned or location.git_dir!=location.common_dir or location.git_dir.path!=gitdir:
            refuse("clone_stale")
        self.ordinary_store(gitdir)
        urls=self.config_values(root,"remote.origin.url",env=env)
        if len(urls)!=1:
            refuse("clone_refs")
        if self.protocol=="file":
            if _chain(Path(urls[0].decode("utf-8")))!=_chain(Path(self.source)):
                refuse("clone_refs")
        elif urls!=(self.source.encode("utf-8"),):
            refuse("clone_refs")
        if empty and ({p.name for p in root.iterdir()}!={".git"} or os.path.lexists(gitdir/"index")):
            refuse("clone_stale")
        config=self.config(root,env=env)
        raw_head,_ = _read_file(gitdir/"HEAD",65536)
        if not raw_head.startswith(b"ref: refs/heads/"):
            refuse("clone_branch_missing")
        branch = _scalar(raw_head)[len(b"ref: refs/heads/"):].decode("utf-8")
        if self.options.branch is not None and branch!=self.options.branch:
            refuse("clone_branch_missing")
        head=_oid(_scalar(self.raw(root,["rev-parse","--verify","HEAD^{commit}"],env=env,limit=128).stdout))
        refs_raw,refs=self.refs(root,env)
        if refs.get("refs/heads/"+branch)!=(head,"") or refs.get("refs/remotes/origin/"+branch)!=(head,""):
            refuse("clone_refs")
        if any(not name.startswith(("refs/heads/","refs/remotes/origin/","refs/tags/")) for name in refs):
            refuse("clone_refs")
        if any(name!="refs/heads/"+branch for name in refs if name.startswith("refs/heads/")):
            refuse("clone_refs")
        refspec=("+refs/heads/"+branch+":refs/remotes/origin/"+branch if self.options.single else
                 "+refs/heads/*:refs/remotes/origin/*")
        for key,expected in (("remote.origin.fetch",refspec),("branch."+branch+".remote","origin"),
                             ("branch."+branch+".merge","refs/heads/"+branch)):
            if self.config_values(root,key,env=env)!=(expected.encode("utf-8"),):
                refuse("clone_refs")
        tips=tuple(v[0] for k,v in refs.items() if k.startswith("refs/remotes/origin/") and not v[1])
        if not tips or self.options.single and len(tips)!=1:
            refuse("clone_refs")
        shallow=_scalar(self.raw(root,["rev-parse","--is-shallow-repository"],env=env,limit=128).stdout)
        if shallow not in (b"true",b"false") or shallow==b"true" and self.options.depth is None:
            refuse("clone_depth")
        boundaries=set()
        if shallow==b"true":
            contents,_=_read_file(gitdir/"shallow",LIMIT)
            if not contents.endswith(b"\n"):
                refuse("clone_depth")
            boundaries={_oid(x) for x in contents.splitlines()}
            if not boundaries:
                refuse("clone_depth")
        elif os.path.lexists(gitdir/"shallow"):
            refuse("clone_depth")
        if self.options.depth is not None:
            graph=self.raw(root,["rev-list","--parents","--topo-order","--stdin","--"],env=env,
                           stdin=("\n".join(dict.fromkeys(tips))+"\n").encode()).stdout
            _depth_proof(graph,tips,boundaries,self.options.depth)
        tree,folders=_tree(self.raw(root,["ls-tree","-r","-z",head,"--"],env=env).stdout)
        blobs=tuple(sorted({value[1] for value in tree.values() if value[0]!=b"160000"}))
        sizes={}
        for i in range(0,len(blobs),4096):
            batch=blobs[i:i+4096]
            raw=self.raw(root,["cat-file","--batch-check"],env=env,limit=len(batch)*128,
                         stdin=("\n".join(batch)+"\n").encode()).stdout
            rows=raw.splitlines()
            if len(rows)!=len(batch) or any(len(row.split())!=3 or row.split()[:2]!=[oid.encode(),b"blob"]
                     or not row.split()[2].isdigit() for oid,row in zip(batch,rows)):
                refuse("clone_objects")
            sizes.update((oid,int(row.split()[2])) for oid,row in zip(batch,rows))
        lfs=False
        for path,(_,oid) in tree.items():
            if path.rsplit("/",1)[-1].lower()==".gitattributes":
                if tree[path][0]==b"160000":
                    refuse("clone_attributes")
                lfs=_attributes(self.raw(root,["cat-file","blob",oid],env=env,limit=65536).stdout) or lfs
        stamps=tuple((name,_stamp(_check_path(gitdir/name))) for name in
                     ("HEAD","config","packed-refs","shallow","refs/heads/"+branch)
                     if os.path.lexists(gitdir/name))
        summary=CloneSummary(shallow=shallow==b"true", requested_depth=self.options.depth,
                             single=self.options.single,lfs=lfs)
        return location,_Metadata(branch,head,refs_raw,summary.shallow,summary,config,tree,folders,sizes,stamps)

    def validate_after(self, metadata, owned, env, prefix, isolated):
        root=self.plan.path
        idx=self.raw(root,["ls-files","--stage","-z"],env=env).stdout
        expected={p:(mode,oid) for p,(mode,oid) in metadata.tree.items()}
        actual={}
        for row in records(idx):
            header,sep,path=row.partition(b"\t")
            fields=header.split(b" ")
            name=validate_path(path)
            if not sep or len(fields)!=3 or fields[2]!=b"0" or name in actual:
                refuse("clone_checkout")
            actual[name]=(fields[0],_oid(fields[1]))
        if actual!=expected:
            refuse("clone_checkout")
        found=set(); found_dirs=set(); stack=[root]
        while stack:
            folder=stack.pop()
            for p in folder.iterdir():
                self.remaining()
                if p==root/".git":
                    continue
                path=p.relative_to(root).as_posix()
                if path in metadata.folders:
                    _chain(p);found_dirs.add(path);stack.append(p)
                elif path in expected:
                    if expected[path][0]==b"160000":
                        _chain(p)
                        if any(p.iterdir()):
                            refuse("clone_checkout")
                    else:
                        _check_path(p)
                    found.add(path)
                else:
                    refuse("clone_stale")
        if found!=expected.keys() or found_dirs!=metadata.folders:
            refuse("clone_checkout")
        # Confirm effective cached filter names and exact bytes of all pointer
        # blobs. This also catches an unexpected CRLF conversion of a pointer.
        if metadata.summary.lfs and expected:
            paths=tuple(p.encode("utf-8") for p,(mode,oid) in expected.items() if mode!=b"160000")
            if paths:
                attrs=records(self.raw(root,["check-attr","--cached","-z","--stdin","filter"],
                    env=isolated,stdin=b"\0".join(paths)+b"\0").stdout)
                if len(attrs)!=len(paths)*3:
                    refuse("clone_attributes")
                for i,path in enumerate(paths):
                    got,key,value=attrs[i*3:i*3+3]
                    if got!=path or key!=b"filter" or value not in (b"lfs",b"unset",b"unspecified"):
                        refuse("clone_attributes")
                    if value!=b"lfs":
                        continue
                    name=path.decode("utf-8");oid=expected[name][1]
                    if metadata.sizes[oid]>1024:
                        continue
                    raw=self.raw(root,["cat-file","blob",oid],env=isolated,limit=1024).stdout
                    if raw.startswith(b"version https://git-lfs.github.com/spec/v1"):
                        written,_=_read_file(root/name,1024)
                        if written!=raw:
                            refuse("clone_checkout")
        status=self.raw(root,[*prefix,"status","--ignore-submodules=all","--porcelain=v1","-z","--untracked-files=all"],env=isolated).stdout
        if status:
            refuse("clone_checkout")
        _, fresh=self.proof(owned,empty=False,env=env)
        if fresh!=metadata:
            refuse("clone_stale")

    def run(self, source, *, protocol):
        root=self.plan.path
        if protocol not in ("file","https","ssh") or not self.options.advanced:
            refuse("clone_options")
        local=protocol=="file"
        self.source,self.protocol=source,protocol
        if self.options.branch is not None:
            res=self.raw(root.parent,["check-ref-format","refs/heads/"+self.options.branch],check=False,limit=4096)
            if res.returncode:
                refuse("clone_branch")
        with ExitStack() as stack:
            k,_,_=stack.enter_context(_pinned(root))
            if _chain(root.parent)!=self.plan.parent or os.path.lexists(root):
                refuse("clone_stale")
            self.config(root.parent)
            self.verify_external_attributes(root.parent)
            if local:
                source_dir=self.verify_source(source)
                source_identity=_chain(source_dir)
                stack.enter_context(_pinned(source_dir))
                stack.enter_context(_handle(k,source_dir,directory=True))
                stack.enter_context(_handle(k,source_dir/"config",stable=True))
                if _chain(source_dir)!=source_identity:
                    refuse("clone_stale")
                self.config(Path(source))
            # Known-empty scoped config/attrs for the checkout, including old
            # Git that predates GIT_CONFIG_GLOBAL. Keep any selected builtin
            # conversion values, never unknown hooks or external filters.
            home=Path(stack.enter_context(TemporaryDirectory(prefix="gitvis-clone-")))
            (home/"git").mkdir()
            (home/"hooks").mkdir()
            for file in (home/".gitconfig",home/"git/config"):
                file.touch(exist_ok=False)
                stack.enter_context(_handle(k,file,stable=True))
            for folder in (home,home/"git",home/"hooks"):
                stack.enter_context(_pinned(folder))
                stack.enter_context(_handle(k,folder,directory=True))
            isolated={**self.local,"GIT_CONFIG_NOSYSTEM":"1","GIT_CONFIG_GLOBAL":str(home/".gitconfig"),
                      "HOME":str(home),"USERPROFILE":str(home),"XDG_CONFIG_HOME":str(home),
                      "GIT_ATTR_NOSYSTEM":"1","GIT_LFS_SKIP_SMUDGE":"1"}
            transport={**(isolated if local else self.local),"GIT_ALLOW_PROTOCOL":protocol}
            first_prefix=_prefix((*_LOCAL,"core.hooksPath="+str(home/"hooks")))
            # This is our newly created empty target, never a pre-existing
            # empty destination. Native clone may leave partial metadata.
            root.mkdir()
            owned=_chain(root)
            stack.enter_context(_handle(k,root,directory=True))
            if _chain(root)!=owned or _chain(root.parent)!=self.plan.parent or any(root.iterdir()):
                refuse("clone_stale")
            self.raw(root.parent,[*first_prefix,*args_for_clone(source,root,self.options,local=local)],
                     env=transport,write=True)
            gitdir=root/".git"
            stack.enter_context(_handle(k,gitdir,directory=True))
            # The effective config is reviewed without following includes;
            # checkout uses pinned local config and a known-empty global
            # environment. Native builtin text conversions are retained.
            location,prior=self.proof(owned,empty=True,env=self.local)
            stable=("HEAD","config","packed-refs","shallow","refs/heads/"+prior.branch)
            for name in stable:
                if os.path.lexists(gitdir/name):
                    stack.enter_context(_handle(k,gitdir/name,stable=True))
            self.verify_external_attributes(root)
            loc2,late=self.proof(owned,empty=True,env=self.local)
            if loc2!=location or late!=prior:
                refuse("clone_stale")
            conversion=self.conversion(prior.config)
            command_prefix=_prefix((*_LOCAL,*_LFS_SKIP,*conversion,"core.hooksPath="+str(home/"hooks")))
            # For the postproof, use the same local-only environment for
            # actual native status, with effective config reviewed separately.
            self.raw(root,[*command_prefix,"read-tree","-m","-u",prior.head],env=isolated,write=True)
            self.validate_after(prior,owned,self.local,command_prefix,isolated)
            return CloneCheckout(location=location,branch=prior.branch,head=prior.head,summary=prior.summary)
