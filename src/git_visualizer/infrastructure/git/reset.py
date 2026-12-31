"""Bound the destructive scope of Reset without following worktree links."""
from git_visualizer.localization import tr

import hashlib
import os
import stat
import time
import re

from git_visualizer.domain.models.commit import is_full_commit_hash
from git_visualizer.domain.models.reset import ResetMode, validate_reset
from .git_errors import GitTimeoutError


def reset_arguments(oid: str, mode: ResetMode) -> list[str]:
    validate_reset(oid, mode)
    return ["-c", "submodule.recurse=false", "reset", "--" + mode.value, oid, "--"]


def _unsafe():
    return ValueError(tr('Не удалось безопасно определить область сброса. Запись отменена.'))


def records(raw, *, index):
    if not raw:
        return {}
    rows = raw.split("\0")
    if rows.pop() != "" or "\ufffd" in raw:
        raise _unsafe()
    result = {}
    for row in rows:
        meta, sep, name = row.partition("\t")
        parts = name.split("/")
        if not sep or any(not p or p in (".", "..") or p.lower() == ".git" for p in parts):
            raise _unsafe()
        bits = meta.split(" ")
        if len(bits) != 3:
            raise _unsafe()
        mode, oid, stage = bits if index else (bits[0], bits[2], "0")
        if (stage != "0" or mode not in {"100644","100755","120000","160000"}
                or not is_full_commit_hash(oid) or name in result
                or (not index and bits[1] != ("commit" if mode == "160000" else "blob"))):
            raise _unsafe()
        result[name] = (mode, oid)
    return result


def reset_evidence(root, run, oid, mode, timeout):
    validate_reset(oid, mode)
    if run(["cat-file", "-t", oid], timeout=timeout).stdout.rstrip("\n") != "commit":
        raise ValueError(tr('Цель сброса не является коммитом.'))
    if mode is ResetMode.SOFT:
        return ""
    index_raw = run(["ls-files", "--stage", "-z"], timeout=timeout).stdout
    index = records(index_raw, index=True)
    digest = hashlib.sha256()
    def add(*parts):
        for part in parts:
            raw = part if isinstance(part, bytes) else str(part).encode("utf-8", "surrogatepass")
            digest.update(len(raw).to_bytes(8, "big")); digest.update(raw)
    # Includes index flags (intent-to-add, skip-worktree, assume-unchanged).
    add(index_raw, run(["ls-files", "--stage", "--debug", "-z"], timeout=timeout).stdout)
    if mode is ResetMode.MIXED:
        return digest.hexdigest()
    trees = [records(run(["ls-tree", "-r", "-z", ref], timeout=timeout).stdout, index=False)
             for ref in (oid, "HEAD")]
    # Union includes staged additions/deletions and paths newly introduced by the target.
    # Refuse gitlink/file/descendant transitions rather than enter or replace a submodule.
    all_entries = [index, *trees]
    links = {key for mapping in all_entries for key, val in mapping.items() if val[0] == "160000"}
    names = {key for mapping in all_entries for key in mapping}
    folded = {}
    for name in names:
        parts = name.split("/")
        if os.name == "nt" and any(
            any(ord(c) < 32 or c in '<>:"\\\\|?*' for c in p)
            or p.endswith((" ", ".")) or re.search(r"~\d", p)
            or re.fullmatch(r"(?:CON|PRN|AUX|NUL|CONIN\$|CONOUT\$|(?:COM|LPT)[1-9¹²³])(?:\..*)?", p, re.I)
            for p in parts
        ):
            raise _unsafe()
        for n in range(1, len(parts)+1):
            prefix = "/".join(parts[:n])
            canon = os.path.normcase(prefix)
            if folded.setdefault(canon, prefix) != prefix:
                raise _unsafe()
            if prefix in links and (n < len(parts) or any(
                    prefix in m and m[prefix][0] != "160000" for m in all_entries)):
                raise _unsafe()
        # A file replacing an ancestor of a gitlink is also unsafe.
        if name in links and any("/".join(parts[:n]) in names for n in range(1, len(parts))):
            raise _unsafe()
    deadline = time.monotonic() + timeout
    def check_time():
        if time.monotonic() > deadline:
            raise GitTimeoutError(timeout, command=("git", "reset", "preview"))
    def stamp(rel, *, descend):
        check_time()
        path = root / rel
        try:
            st = path.lstat()
        except FileNotFoundError:
            add(rel, "absent"); return False
        mode_bits = st.st_mode
        add(rel, mode_bits)
        if stat.S_ISLNK(mode_bits):
            if not descend:
                raise _unsafe()
            add(os.readlink(path)); return False
        if getattr(st, "st_reparse_tag", 0):
            raise _unsafe()
        if stat.S_ISREG(mode_bits):
            h = hashlib.sha256()
            with path.open("rb") as f:
                if not os.path.samestat(st, os.fstat(f.fileno())):
                    raise _unsafe()
                while chunk := f.read(1024 * 1024):
                    check_time(); h.update(chunk)
            after = path.lstat()
            if not os.path.samestat(st, after) or (st.st_size,st.st_mtime_ns) != (after.st_size,after.st_mtime_ns):
                raise _unsafe()
            add(h.digest()); return False
        if not stat.S_ISDIR(mode_bits):
            raise _unsafe()
        if os.path.lexists(path / ".git"):
            raise _unsafe()
        if descend:
            for child in sorted(os.listdir(path)):
                stamp(rel + "/" + child, descend=True)
        return True
    try:
        # Only recurse into a directory when Git expects a file at that path.
        # Ordinary parent directories are inspected, never enumerated.
        parents = {}
        for name in sorted(names):
            parts = name.split("/")
            blocked = False
            for n in range(1,len(parts)):
                parent = "/".join(parts[:n])
                if parent not in parents:
                    parents[parent] = stamp(parent, descend=False)
                if not parents[parent]:
                    blocked = True; break
            if blocked:
                continue
            if name in links:
                path = root / name
                if os.path.lexists(path):
                    st = path.lstat()
                    if not stat.S_ISDIR(st.st_mode) or getattr(st,"st_reparse_tag",0):
                        raise _unsafe()
                    # Do not silently exclude an ordinary untracked directory at a
                    # new gitlink. Its children are not established submodule data.
                    if all(name in m and m[name][0] == "160000" for m in all_entries
                           ) and os.path.lexists(path / ".git"):
                        add(name, "excluded-gitlink")
                    elif not os.listdir(path):
                        add(name, "empty-gitlink")
                    else:
                        raise _unsafe()
                else:
                    add(name, "absent-gitlink")
                continue
            stamp(name, descend=True)
    except (OSError, UnicodeError, RecursionError) as exc:
        raise _unsafe() from exc
    return digest.hexdigest()
