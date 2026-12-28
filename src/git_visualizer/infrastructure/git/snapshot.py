"""Literal, bounded object reads; Git paths are never opened as filesystem paths."""
import os
import re
from pathlib import Path

from git_visualizer.domain.models.snapshot import TREE_LEVEL_LIMIT, TreeEntry, require_oid
from git_visualizer.domain.models.local_refresh import check_local_refresh
from git_visualizer.infrastructure.git.git_errors import (
    GitLocalReadUnavailable, GitOutputParseError, GitReadLimitError,
)

# The logical bound (10,000 entries) is enforced independently; the byte cap
# also rejects pathological records before the parser allocates unbounded data.
TREE_OUTPUT_BYTES = 64 * 1024 * 1024
_PROMISOR_KEYS = r"^extensions\.partialclone$|^remote\..*\.(promisor|partialclonefilter)$"
_MODES = {b"040000": b"tree", b"100644": b"blob", b"100755": b"blob",
          b"120000": b"blob", b"160000": b"commit"}
_DECIMAL = re.compile(rb"[0-9]+\Z")


def tree_arguments(oid: str) -> list[str]:
    require_oid(oid)
    return ["-c", "core.quotePath=false", "ls-tree", "-z", "-l", oid, "--"]


def parse_tree(raw: bytes, *, command=()) -> tuple[TreeEntry, ...]:
    if not raw:
        return ()
    def invalid():
        return GitOutputParseError("Invalid ls-tree record", command=command)
    if not raw.endswith(b"\0"):
        raise invalid()
    if raw.count(b"\0") > TREE_LEVEL_LIMIT:
        raise GitReadLimitError(TREE_LEVEL_LIMIT, "entries", command=command)
    result = []
    names = set()
    for record in raw[:-1].split(b"\0"):
        head, sep, name = record.partition(b"\t")
        fields = head.split(b" ")
        fields = [field for field in fields if field]
        if not sep or len(fields) != 4 or not name or name in (b".", b"..") or b"/" in name:
            raise invalid()
        mode, kind, oid_raw, size_raw = fields
        if _MODES.get(mode) != kind or name in names:
            raise invalid()
        try:
            oid = oid_raw.decode("ascii")
            require_oid(oid)
            if kind == b"blob":
                if not _DECIMAL.fullmatch(size_raw):
                    raise invalid()
                size = int(size_raw)
            elif size_raw == b"-":
                size = None
            else:
                raise invalid()
        except (UnicodeError, ValueError):
            raise invalid() from None
        try:
            display = name.decode("utf-8", errors="strict")
            addressable = True
        except UnicodeDecodeError:
            display, addressable = name.decode("utf-8", errors="backslashreplace"), False
        names.add(name)
        result.append(TreeEntry(name=display, raw_name=name, mode=mode.decode(),
                                type=kind.decode(), oid=oid, size=size, addressable=addressable))
    return tuple(result)


class LocalObjectReader:
    """One local-read chain, with an explicit feature probe before object access.

    GitRunner sets GIT_OPTIONAL_LOCKS=0 and disables every transport; supported
    Git additionally receives --no-lazy-fetch. Old Git with any uncertain
    promisor/alternate storage is rejected before object access.
    """
    def __init__(self, runner, path: Path, timeout: float, *, cancelled=None):
        self.runner, self.path, self.timeout = runner, path, timeout
        self._cancelled = cancelled
        self.check_current()
        self.prefix = self._guard()

    def check_current(self):
        check_local_refresh(self._cancelled)

    def _raw(self, args, *, limit, check=True, stdin_data=None):
        self.check_current()
        options = {"stdin_data": stdin_data} if stdin_data is not None else {}
        result = self.runner.run_bytes(args, cwd=self.path, timeout=self.timeout,
                                       max_bytes=limit, check=check, **options)
        # No process is abandoned: cancellation is checked only after the
        # exact owned Git child/Job has actually completed.
        self.check_current()
        return result

    @staticmethod
    def no_lazy_prefix(runner, path, timeout):
        if callable(getattr(type(runner), "probe_no_lazy_fetch", None)):
            support = runner.probe_no_lazy_fetch(cwd=path, timeout=timeout)
        else:
            support = runner.run_bytes(["--no-lazy-fetch", "--version"], cwd=path,
                                       timeout=timeout, max_bytes=65536, check=False)
        if support.returncode == 0:
            return ["--no-lazy-fetch"]
        if support.returncode == 129 and "unknown option" in support.stderr.lower():
            return []
        raise GitLocalReadUnavailable("Cannot determine local Git read capability")

    def _guard(self):
        prefix = self.no_lazy_prefix(self.runner, self.path, self.timeout)
        conf = self._raw(["config", "--null", "--name-only", "--get-regexp", _PROMISOR_KEYS],
                         limit=1024 * 1024, check=False)
        if conf.returncode not in (0, 1) or (conf.returncode == 1 and (conf.stdout or conf.stderr)):
            raise GitLocalReadUnavailable("Cannot determine partial clone configuration")
        if conf.returncode == 0 and not conf.stdout.endswith(b"\0"):
            raise GitLocalReadUnavailable("Cannot determine partial clone configuration")
        # Inspect the actual object store as well as configuration. The
        # capability on modern Git makes even uncertain stores local-only;
        # old Git must fail closed if an alternate or promisor is detected.
        uncertain = bool(conf.stdout or os.environ.get("GIT_ALTERNATE_OBJECT_DIRECTORIES"))
        if not prefix and uncertain:
            raise GitLocalReadUnavailable("Partial clone or uncertain alternative object storage")
        try:
            storage = self._raw(["rev-parse", "--git-path", "objects"], limit=65536)
            raw = storage.stdout.removesuffix(b"\n")
            if not raw or b"\0" in raw or b"\n" in raw:
                raise ValueError
            path = Path(raw.decode("utf-8", errors="strict"))
            if not path.is_absolute():
                path = self.path / path
            if not path.is_dir():
                raise ValueError
            alternatives = path / "info" / "alternates"
            try:
                alternatives.stat()
            except FileNotFoundError:
                pass
            else:
                uncertain = True
            try:
                uncertain |= any(x.name.endswith(".promisor") for x in (path / "pack").iterdir())
            except FileNotFoundError:
                pass
        except (OSError, UnicodeError, ValueError):
            uncertain = True
        if not prefix and uncertain:
            raise GitLocalReadUnavailable("Partial clone or uncertain alternative object storage")
        self.check_current()
        return prefix

    def run(self, args, *, limit, check=True, stdin_data=None):
        return self._raw([*self.prefix, *args], limit=limit, check=check, stdin_data=stdin_data)

    def list_tree(self, oid):
        result = self.run(tree_arguments(oid), limit=TREE_OUTPUT_BYTES)
        return parse_tree(result.stdout, command=result.command)

    def first_parent(self, oid):
        require_oid(oid)
        result = self.run(["cat-file", "-p", oid], limit=TREE_OUTPUT_BYTES)
        header, sep, _body = result.stdout.partition(b"\n\n")
        if not sep or not header.startswith(b"tree "):
            raise GitOutputParseError("Invalid commit object headers", command=result.command)
        for record in header.split(b"\n"):
            if record.startswith(b"parent "):
                try:
                    parent = record[7:].decode("ascii")
                    require_oid(parent)
                except (UnicodeError, ValueError):
                    raise GitOutputParseError("Invalid physical parent", command=result.command) from None
                return parent
        return None

    def read_blob(self, oid, max_bytes):
        require_oid(oid)
        if type(max_bytes) is not int or max_bytes < 0:
            raise ValueError("Invalid byte limit")
        # cat-file blob can peel a tag; do not silently substitute another
        # object for a corrupted tree entry.
        object_type = self.run(["cat-file", "-t", oid], limit=128)
        if object_type.stdout != b"blob\n":
            raise GitOutputParseError("Snapshot object is not a blob", command=object_type.command)
        result = self.run(["cat-file", "-s", oid], limit=128)
        size_text = result.stdout.removesuffix(b"\n")
        if not _DECIMAL.fullmatch(size_text):
            raise GitOutputParseError("Invalid blob size", command=result.command)
        size = int(size_text)
        if size > max_bytes:
            raise GitReadLimitError(max_bytes, "bytes", command=result.command, actual=size)
        blob = self.run(["cat-file", "blob", oid], limit=size)
        if len(blob.stdout) != size:
            raise GitOutputParseError("Blob size mismatch", command=blob.command)
        return blob.stdout
