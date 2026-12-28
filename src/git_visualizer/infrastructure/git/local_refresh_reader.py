"""Bounded local readers for automatic status and diff.

A transport denylist alone cannot prevent an external fsmonitor or clean filter.
Inspect only effective configuration names, index paths and applicable attributes
before executing a status/diff. A configured but unused LFS/filter driver is not
a reason to disable automatic updates for an ordinary repository.
"""

import hashlib
import os
import re
from pathlib import Path

from git_visualizer.domain.models.local_refresh import LocalRefs
from git_visualizer.infrastructure.git.git_errors import (
    GitError, GitLocalReadUnavailable, GitOutputParseError,
)
from git_visualizer.infrastructure.git.git_runner import GitResult
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader

MAX_LOCAL_BYTES = 64 * 1024 * 1024
REF_ARGUMENTS = [
    "for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)",
    "refs/heads", "refs/remotes", "refs/tags", "refs/stash",
]
_UNSAFE_KEYS = frozenset({
    "core.fsmonitor", "core.hookspath", "core.attributesfile",
    "diff.external",
})
_FILTER = re.compile(r"^filter\.(.+)\.(?:clean|process|smudge|required)$", re.I)
_OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_READ_VERBS = frozenset({
    "branch", "rev-parse", "for-each-ref", "log", "status", "diff",
    "ls-files", "stash", "remote", "rev-list", "cat-file", "show-ref",
    "merge-base", "check-ref-format", "config", "diff-tree",
})


def records(raw: bytes) -> list[bytes]:
    if not raw:
        return []
    if not raw.endswith(b"\0"):
        raise GitLocalReadUnavailable("Incomplete local NUL protocol")
    return raw[:-1].split(b"\0")


def parse_local_refs(raw: bytes) -> LocalRefs:
    graph, stash = [], []
    if raw and not raw.endswith(b"\n"):
        raise GitLocalReadUnavailable("Incomplete local ref protocol")
    for line in raw.split(b"\n")[:-1]:
        fields = line.split(b"\0")
        if (len(fields) != 3 or not _OID.fullmatch(fields[1]) or
                not (fields[0] == b'refs/stash' or fields[0].startswith((b'refs/heads/', b'refs/remotes/', b'refs/tags/')))):
            raise GitLocalReadUnavailable("Invalid local ref protocol")
        try:
            fields[0].decode("utf-8", errors="strict")
            fields[2].decode("utf-8", errors="strict")
        except UnicodeError as error:
            raise GitLocalReadUnavailable("Invalid local ref name encoding") from error
        (stash if fields[0] == b"refs/stash" else graph).append(line)
    return LocalRefs(graph=hashlib.sha256(b"\n".join(graph)).hexdigest(),
                     stash=hashlib.sha256(b"\n".join(stash)).hexdigest())


class LocalRefreshReader:
    def __init__(self, runner, path: Path, *, cancelled=None):
        # Trace destinations may themselves write files or use external I/O.
        if any(key.startswith("GIT_TRACE") and value not in ("", "0", "false")
               for key, value in os.environ.items()):
            raise GitLocalReadUnavailable("Unverified Git trace destination")
        if os.environ.get("GIT_EXTERNAL_DIFF"):
            raise GitLocalReadUnavailable("External diff command is configured")
        try:
            self.reader = LocalObjectReader(runner, path, 30, cancelled=cancelled)
        except GitLocalReadUnavailable:
            raise
        except GitError as error:
            raise GitLocalReadUnavailable('Cannot establish local reader safety') from error
        self._guard()

    def _raw(self, args, *, limit=MAX_LOCAL_BYTES, check=True, stdin_data=None):
        return self.reader.run(["--no-pager", *args], limit=limit, check=check,
                               stdin_data=stdin_data)

    def _guard(self):
        try:
            self._verify_effective_config()
        except GitLocalReadUnavailable:
            raise
        except (GitError, OSError) as error:
            raise GitLocalReadUnavailable('Cannot establish safe effective configuration') from error

    def _verify_effective_config(self):
        names = self._raw(["config", "--null", "--name-only", "--list"], limit=1024 * 1024)
        drivers = set()
        for raw in records(names.stdout):
            try:
                key = raw.decode("utf-8", errors="strict")
            except UnicodeError as error:
                raise GitLocalReadUnavailable("Unknown effective Git configuration") from error
            if key.lower() in _UNSAFE_KEYS:
                raise GitLocalReadUnavailable("An external Git command or attribute file is configured")
            match = _FILTER.fullmatch(key)
            if match:
                drivers.add(match[1].casefold())

        # Status may invoke a child Git for initialized submodules with an
        # independent config. Reject gitlinks rather than silently omit them.
        paths = []
        seen = set()
        for row in records(self._raw(["ls-files", "--stage", "-z"]).stdout):
            header, tab, path = row.partition(b"\t")
            fields = header.split(b" ")
            if not tab or len(fields) != 3 or not path or not _OID.fullmatch(fields[1]):
                raise GitLocalReadUnavailable("Cannot determine tracked path attributes")
            if fields[0] == b"160000":
                raise GitLocalReadUnavailable("Submodule local refresh is not proven safe")
            try:
                path.decode("utf-8", errors="strict")
            except UnicodeError as error:
                raise GitLocalReadUnavailable("Unaddressable tracked path") from error
            if path not in seen:
                paths.append(path)
                seen.add(path)

        if drivers and paths:
            output = self._raw(["check-attr", "-z", "--stdin", "filter"],
                               stdin_data=b"\0".join(paths) + b"\0")
            fields = records(output.stdout)
            if len(fields) != 3 * len(paths):
                raise GitLocalReadUnavailable("Cannot determine applicable Git filters")
            for index, path in enumerate(paths):
                actual, attribute, value = fields[index*3:index*3+3]
                if actual != path or attribute != b"filter":
                    raise GitLocalReadUnavailable("Unexpected attribute protocol")
                try:
                    driver = value.decode("utf-8", errors="strict").casefold()
                except UnicodeError as error:
                    raise GitLocalReadUnavailable("Unknown Git filter") from error
                if driver in drivers:
                    raise GitLocalReadUnavailable("An external filter applies to a tracked file")

    def ref_evidence(self) -> LocalRefs:
        return parse_local_refs(self._raw(REF_ARGUMENTS).stdout)

    def finish(self):
        # Discard a sample if an external process changed safety-relevant
        # config or attributes while it was being collected.
        self._guard()

    def run(self, args, *, check=True, stdin_data=None) -> GitResult:
        # A deliberately narrow facade: never allow a mutation through it,
        # including a future accidental call to GitRepository's write methods.
        rest = list(args)
        while rest and rest[0] in {"--no-optional-locks", "--literal-pathspecs", "--no-replace-objects"}:
            rest.pop(0)
        while rest and rest[0] == "-c":
            if len(rest) < 3 or rest[1] not in {"core.quotePath=false", "core.quotePath=true", "color.ui=false"}:
                raise GitLocalReadUnavailable("Unsupported local Git override")
            del rest[:2]
            while rest and rest[0] in {"--literal-pathspecs", "--no-optional-locks"}:
                rest.pop(0)
        if not rest or rest[0] not in _READ_VERBS:
            raise GitLocalReadUnavailable("Unsupported automatic Git command")
        verb = rest[0]
        if verb == "branch" and rest != ["branch", "--show-current"]:
            raise GitLocalReadUnavailable("Unsupported automatic branch command")
        if verb == "stash" and rest[1:2] != ["list"]:
            raise GitLocalReadUnavailable("Unsupported automatic stash command")
        if verb == "remote" and rest != ["remote", "-v"]:
            raise GitLocalReadUnavailable("Unsupported automatic remote command")
        if verb == "config" and not any(flag in rest for flag in ("--get", "--get-all", "--get-regexp", "--list")):
            raise GitLocalReadUnavailable("Unsupported automatic config command")

        actual = list(args)
        if verb in {"status", "diff", "diff-tree"}:
            self._guard()
        if verb == "stash":
            actual.insert(actual.index("list") + 1, "--no-show-signature")
        if verb == "log" and "--no-show-signature" not in actual:
            actual.insert(actual.index("log") + 1, "--no-show-signature")
        if verb in {"diff", "diff-tree", "log"}:
            # Preserve the existing literal arguments, and suppress external
            # executable transforms even for read helpers used by conflict state.
            index = actual.index(verb) + 1
            for flag in ("--no-ext-diff", "--no-textconv"):
                options = actual[:actual.index("--")] if "--" in actual else actual
                if flag not in options:
                    actual.insert(index, flag)
        result = self._raw(actual, check=check, stdin_data=stdin_data)
        if verb == 'status' and result.returncode == 0:
            tokens = records(result.stdout)
            if (not any(token.startswith(b'# branch.oid ') for token in tokens) or
                    not any(token.startswith(b'# branch.head ') for token in tokens)):
                raise GitOutputParseError('Incomplete porcelain branch headers', command=result.command)
        try:
            stdout = result.stdout.decode("utf-8", errors="strict")
        except UnicodeError as error:
            raise GitOutputParseError("Unreadable local Git output", command=result.command) from error
        return GitResult(command=result.command, returncode=result.returncode, stdout=stdout,
                         stderr=result.stderr, raw_stdout=result.stdout)
