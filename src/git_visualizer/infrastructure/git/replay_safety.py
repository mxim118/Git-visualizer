"""Read-only, bounded safety proof shared by history rewrite/owned continuation.

This does not run hooks, filters, network commands or checkouts. It rejects
uncertain storage, physical paths and effective configuration before replay.
"""
import hashlib
import os
import re
import stat
from pathlib import Path
from time import monotonic

from git_visualizer.infrastructure.git.local_refresh_reader import records
from git_visualizer.infrastructure.git.bisect_markers import found_markers
from git_visualizer.infrastructure.git.repository_location import read_location
from git_visualizer.infrastructure.git.replay_receipt import _check_path
from git_visualizer.infrastructure.git.rebase_state import _scalar
from git_visualizer.infrastructure.git.git_errors import GitEnvironmentUnverified, GitLocalReadUnavailable
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader

OID = re.compile(rb"[0-9a-f]{40}\Z")
LIMIT = 16 * 1024 * 1024
MAX_PATHS = 10000
MAX_TOTAL_ENTRIES = 200000
MAX_MESSAGE = 65536
REBASE_CONFIG = (
    "core.abbrev=40", "core.commentChar=#", "rebase.abbreviateCommands=false",
    "rebase.instructionFormat=%s", "rebase.updateRefs=false", "rebase.rebaseMerges=false",
    "rerere.enabled=false", "rerere.autoupdate=false", "commit.cleanup=verbatim",
    "submodule.recurse=false", "gc.auto=0", "maintenance.auto=false",
)
REBASE_PREFIX = tuple(x for option in REBASE_CONFIG for x in ("-c", option))
SAFE_GIT_ENV = frozenset({
    "GIT_CONFIG_NOSYSTEM", "GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM",
    "GIT_CEILING_DIRECTORIES", "GIT_TERMINAL_PROMPT", "GIT_OPTIONAL_LOCKS",
    "GIT_EDITOR", "GIT_SEQUENCE_EDITOR",
})
# These settings are known and deliberately pinned at the new command's scope.
_KNOWN_REBASE = {
    "rebase.abbreviatecommands", "rebase.instructionformat", "rebase.updaterefs",
    "rebase.rebasemerges", "rebase.autosquash", "rebase.autostash", "rebase.forkpoint",
    "rebase.stat", "rebase.missingcommitscheck", "rebase.gpgsign",
}
_DANGEROUS = {
    "core.hookspath", "core.fsmonitor", "core.attributesfile", "core.sparsecheckout",
    "core.sparsecheckoutcone", "index.sparse", "core.worktree", "core.splitindex",
    "extensions.worktreeconfig", "extensions.partialclone", "diff.external",
    "notes.rewriteref",
    "core.alternateRefsCommand".lower(), "core.alternateRefsPrefixes".lower(),
    "core.pager", "interactive.difffilter", "gc.recentobjectshook",
}
_RESERVED = re.compile(r"(?i)(?:con|prn|aux|nul|com[1-9¹²³]|lpt[1-9¹²³])(?:\..*)?$")


def fail(reason):
    raise GitLocalReadUnavailable(reason)


def local_environment():
    # The host may inject safe.directory entries for trusted local paths.
    # Preserve them exactly; never allow environment-supplied arbitrary config.
    count_text = os.environ.get("GIT_CONFIG_COUNT", "0")
    if not count_text.isdecimal() or int(count_text) > 32:
        raise GitEnvironmentUnverified("Unverified Git environment config")
    injected = {"GIT_CONFIG_COUNT"}
    for i in range(int(count_text)):
        key, value = f"GIT_CONFIG_KEY_{i}", f"GIT_CONFIG_VALUE_{i}"
        if os.environ.get(key, "").lower() != "safe.directory" or value not in os.environ:
            raise GitEnvironmentUnverified("Unverified Git environment config")
        injected.update((key, value))
    for key, value in os.environ.items():
        upper = key.upper()
        # IDEs install an askpass helper even for a completely local repository.
        # Its inherited command is never used: the child is explicitly pinned to
        # no askpass below. All other unverified Git environment remains refused.
        if upper in injected or upper == "GIT_ASKPASS" or upper == "GIT_PAGER" and value in ("", "cat"):
            continue
        if upper.startswith("GIT_") and upper not in SAFE_GIT_ENV:
            if upper.startswith("GIT_TRACE") and value.lower() in ("", "0", "false"):
                continue
            raise GitEnvironmentUnverified("Unverified Git environment")
    return {**os.environ, "GIT_ALLOW_PROTOCOL": "", "GIT_NO_LAZY_FETCH": "1",
            "GIT_NO_REPLACE_OBJECTS": "1", "GIT_TERMINAL_PROMPT": "0",
            "GIT_SEQUENCE_EDITOR": "true", "GIT_EDITOR": "true",
            "GIT_ASKPASS": "", "SSH_ASKPASS": "", "GCM_INTERACTIVE": "Never"}


def validate_path(raw):
    try:
        path = raw.decode("utf-8", "strict")
    except UnicodeError:
        fail("A path is not representable in Windows")
    parts = path.split("/")
    if any(not p or p in (".", "..") or p.lower() == ".git" or p[-1] in ". "
           or _RESERVED.fullmatch(p) or re.search(r"~[0-9]+(?:\.|$)", p)
           or any(ord(c) < 32 or c in '<>:"\\|?*' for c in p)
           for p in parts):
        fail("An unsafe or ambiguous Windows path occurs in the replay")
    return path


def require_oid(raw):
    if not OID.fullmatch(raw):
        fail("A full SHA-1 object identity is required")
    return raw.decode("ascii")


def message_parts(raw):
    header, separator, body = raw.partition(b"\n\n")
    if not separator or not header.startswith(b"tree "):
        fail("Invalid commit object")
    author = [row for row in header.split(b"\n") if row.startswith(b"author ")]
    if len(author) != 1:
        fail("Unverified commit author")
    return header, body, author[0]


def verify_preservable(body, header=b""):
    # Native pick/fixup cleanup differs across supported versions. Restrict
    # source messages to the common representable subset; no silent amend.
    for line in header.split(b"\n"):
        if line.startswith(b"encoding ") and line[9:].lower() not in (b"utf-8", b"utf8"):
            fail("This Git cannot guarantee the original commit message encoding")
    try:
        body.decode("utf-8", "strict")
    except UnicodeError:
        fail("This Git cannot guarantee the original commit message")
    if (len(body) > MAX_MESSAGE or b"\0" in body or b"\r" in body or not body.endswith(b"\n")
            or not body.strip() or body.startswith(b"\n") or body.endswith(b"\n\n")
            or any(line.rstrip(b" \t") != line for line in body[:-1].split(b"\n"))):
        fail("This Git cannot guarantee the original commit message; use an explicit supported plan")


class ReplaySafety:
    def __init__(self, runner, path, *, timeout=30):
        local_environment()
        self.runner, self.path = runner, path
        self._commit_cache = {}
        self.deadline = monotonic() + min(timeout, 30)
        self.prefix = self._read_prefix(timeout)
        self.location = self._read_location()
        self.config = self._config()
        self._storage()
        self._hooks()

    def _read_prefix(self, timeout):
        return LocalObjectReader(self.runner, self.path, min(timeout, 30)).prefix

    def _read_location(self):
        return read_location(self.runner, self.path)

    def raw(self, args, *, limit=LIMIT, check=True, stdin_data=None):
        remaining = self.deadline - monotonic()
        if remaining <= 0:
            fail("Replay safety proof exceeded the time limit")
        return self.runner.run_bytes([*self.prefix, "--no-pager", "--no-replace-objects", *args],
            cwd=self.path, timeout=remaining, max_bytes=limit, check=check,
            stdin_data=stdin_data, environment=local_environment())

    def _config_names(self):
        return records(self.raw(["config", "--null", "--name-only", "--list"], limit=1024**2).stdout)

    def _config(self, *, names=None, values=None):
        names = self._config_names() if names is None else names
        for raw in names:
            try:
                key = raw.decode("utf-8", "strict").lower()
            except UnicodeError:
                fail("Unverified Git configuration")
            if key == "i18n.commitencoding":
                encoding = self.raw(["config", "--get", key], check=False, limit=128)
                if encoding.returncode or encoding.stdout.strip().lower() not in (b"utf-8", b"utf8"):
                    fail("Unverified commit message encoding")
            if key in {"commit.gpgsign", "rebase.gpgsign", "merge.verifysignatures", "core.fsmonitor",
                       "core.sparsecheckout", "index.sparse", "core.splitindex"}:
                enabled = self.raw(["config", "--bool", "--get", key], check=False, limit=128)
                if enabled.returncode != 0 or enabled.stdout != b"false\n":
                    fail("An unverified signing, sparse-index or filesystem setting is configured")
                continue
            if (key in _DANGEROUS or key.startswith(("include.", "includeif.", "extensions."))
                    and key != "extensions.objectformat"
                    or key.startswith("merge.") and key.endswith(".driver")
                    or key.startswith("rebase.") and key not in _KNOWN_REBASE
                    or key.startswith("remote.") and key.endswith((".promisor", ".partialclonefilter"))):
                fail("Unverified hooks, filters or Git configuration")
        # Only known safety-related config values, not remote credentials or the
        # user's identity. Keep a digest, not raw configuration on disk.
        if values is None:
            result = self.raw(["config", "--null", "--get-regexp",
                r"^(core|rebase|rerere|merge|filter|commit|submodule|extensions|notes|gc|maintenance|sequence|gpg|user|i18n)[.]"],
                check=False, limit=1024**2)
            if result.returncode not in (0, 1) or result.returncode == 1 and result.stdout:
                fail("Cannot verify effective Git configuration")
            values = result.stdout
        return hashlib.sha256(b"\0".join(names) + b"\0\0" + values).hexdigest()

    def _storage(self):
        common = self.location.common_dir.path
        gitdir = self.location.git_dir.path
        for relative in ("objects", "objects/info", "objects/pack", "refs", "refs/heads", "logs", "logs/refs", "logs/refs/heads"):
            self._metadata_path(common, relative, directory=True)
        for relative in ("HEAD", "index", "ORIG_HEAD", "REBASE_HEAD", "CHERRY_PICK_HEAD", "MERGE_MSG", "COMMIT_EDITMSG", "AUTO_MERGE", "logs/HEAD"):
            self._metadata_path(gitdir, relative)
        self._metadata_path(common, "packed-refs")
        for directory, name in ((gitdir, "index.lock"), (gitdir, "HEAD.lock"), (common, "packed-refs.lock")):
            try:
                (directory/name).lstat()
            except FileNotFoundError:
                continue
            fail("A Git metadata lock is already present")
        for path in (common / "info" / "grafts", common / "objects" / "info" / "alternates",
                     common / "shallow", gitdir / "shallow"):
            try:
                path.lstat()
            except FileNotFoundError:
                continue
            fail("Shallow, grafted or alternate history is unsupported")
        try:
            if any(f.name.endswith(".promisor") for f in (common / "objects" / "pack").iterdir()):
                fail("Partial clone replay is unsupported")
        except FileNotFoundError:
            pass
        except OSError:
            fail("Unverified object pack storage")
        self._verify_replaced_history()

    def _verify_replaced_history(self):
        if self.raw(["for-each-ref", "--format=%(refname)", "refs/replace"], limit=65536).stdout:
            fail("Replaced history is unsupported")

    @staticmethod
    def _metadata_path(root, relative, *, directory=False):
        parts = relative.split("/")
        for i in range(len(parts)):
            target = root.joinpath(*parts[:i+1])
            try:
                _check_path(target, directory=directory or i < len(parts)-1)
            except FileNotFoundError:
                return
            except (OSError, ValueError):
                fail("Unverified physical Git metadata path")

    def verify_branch_storage(self, branch):
        validate_path(branch.encode())
        root = self.location.common_dir.path
        self._metadata_path(root, branch)
        self._metadata_path(root, "logs/"+branch)
        try:
            (root/(branch+".lock")).lstat()
        except FileNotFoundError:
            return
        fail("The current branch is locked")

    def _hooks(self):
        common = self.location.common_dir.path
        folder = common / "hooks"
        try:
            _check_path(folder, directory=True)
        except FileNotFoundError:
            pass
        else:
            if any(not path.name.endswith(".sample") for path in folder.iterdir()):
                fail("Unverified repository hooks")
        for path in {common / "info" / "attributes", self.location.git_dir.path / "info" / "attributes"}:
            try:
                info = _check_path(path)
            except FileNotFoundError:
                continue
            if info.st_size:
                fail("Unverified repository attributes")

    def markers(self):
        """No automatic operation may coexist with a new rewrite."""
        root = self.location.git_dir.path
        found = []
        for name in ("rebase-merge", "rebase-apply", "sequencer", "MERGE_HEAD",
                     "CHERRY_PICK_HEAD", "REVERT_HEAD"):
            try:
                _check_path(root/name, directory=name in ("rebase-merge", "rebase-apply", "sequencer"))
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                fail("Unverified operation markers")
            found.append(name)
        try:
            found.extend(sorted(found_markers(root)))
        except (OSError, ValueError):
            fail("Unverified Bisect operation markers")
        return tuple(found)

    def branch(self, *, symbolic=None):
        result = (self.raw(["symbolic-ref", "-q", "HEAD"], check=False, limit=65536)
                  if symbolic is None else symbolic)
        if result.returncode or not result.stdout.endswith(b"\n"):
            fail("A current local branch is required")
        branch = result.stdout[:-1].decode("utf-8", "strict")
        # Git 2.23 lacks --no-recurse. Read the actual worktree-specific
        # scalar HEAD instead; it must name the same ref, not an alias.
        if _scalar(self.location.git_dir.path / "HEAD") != "ref: " + branch:
            fail("A symbolic branch alias cannot be rewritten")
        if not branch.startswith("refs/heads/") or self.raw(["check-ref-format", branch],
                check=False, limit=65536).returncode:
            fail("A current local branch is required")
        self.verify_branch_storage(branch)
        return branch

    def head(self):
        return require_oid(self.raw(["rev-parse", "--verify", "HEAD^{commit}"], limit=128).stdout.strip())

    def commits(self, oids):
        missing = tuple(oid for oid in dict.fromkeys(oids) if oid not in self._commit_cache)
        if not missing:
            return
        if len(missing) > 102:
            fail("Too many commit objects")
        for oid in missing:
            require_oid(oid.encode())
        output = self.raw(["cat-file", "--batch"], stdin_data=("\n".join(missing)+"\n").encode(),
                          limit=len(missing)*(MAX_MESSAGE+128*1024+100)).stdout
        offset = 0
        for oid in missing:
            end = output.find(b"\n", offset, offset+128)
            if end < 0:
                fail("Incomplete commit batch")
            fields = output[offset:end].split()
            if (len(fields) != 3 or fields[0] != oid.encode() or fields[1] != b"commit"
                    or not fields[2].isdigit()):
                fail("Expected commit object")
            size = int(fields[2])
            start, end = end+1, end+1+size
            if size > MAX_MESSAGE+128*1024 or output[end:end+1] != b"\n":
                fail("Invalid commit batch size")
            self._commit_cache[oid] = message_parts(output[start:end])
            offset = end+1
        if offset != len(output):
            fail("Unexpected commit batch data")

    def commit(self, oid):
        self.commits((oid,))
        return self._commit_cache[oid]

    def range(self, base, head, *, verify_messages=True):
        if base == head:
            fail("The source range is empty")
        require_oid(base.encode())
        require_oid(head.encode())
        check = self.raw(["merge-base", "--is-ancestor", base, head], check=False, limit=1024)
        if check.returncode:
            fail("The selected base is not an ancestor of the current branch")
        listing = self.raw(["rev-list", "--topo-order", "--parents", "--max-count=101",
                            base + ".." + head, "--"], limit=32768).stdout.splitlines()
        if not 1 <= len(listing) <= 100:
            fail("The source range must contain 1–100 commits")
        parent, result = head, []
        self.commits(tuple(require_oid(line.split()[0]) for line in listing if line.split()))
        for line in listing:
            row = line.split()
            if len(row) != 2 or require_oid(row[0]) != parent:
                fail("The range is not a continuous linear chain")
            oid, parent = require_oid(row[0]), require_oid(row[1])
            header, message, _ = self.commit(oid)
            if [r[7:] for r in header.split(b"\n") if r.startswith(b"parent ")] != [parent.encode()]:
                fail("A physically linear history is required")
            if verify_messages:
                verify_preservable(message, header)
            subject = message.split(b"\n", 1)[0].decode("utf-8", "replace")
            result.append((oid, subject[:300]))
        if parent != base:
            fail("The physical source chain does not reach the base")
        return tuple(reversed(result))

    def refs(self, *, except_branch=None):
        listing = self.raw(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)"]).stdout
        result = []
        if listing and not listing.endswith(b"\n"):
            fail("Incomplete ref listing")
        for row in listing.splitlines():
            fields = row.split(b"\0")
            if len(fields) != 3 or not fields[0].startswith(b"refs/") or not OID.fullmatch(fields[1]):
                fail("Unverified refs")
            if fields[0] != (except_branch or "").encode("utf-8"):
                result.append(row)
        return hashlib.sha256(b"\n".join(result)).hexdigest()

    def tracked(self):
        owned_paths = set()
        # On both supported Git versions -v and --stage compose: the H/M
        # flag prefixes each exact stage row. Assess flags and index OIDs
        # from the same fresh listing, without a second process.
        rows = records(self.raw(["ls-files", "-v", "--stage", "-z"]).stdout)
        for row in rows:
            if row[:2] not in (b"H ", b"M "):
                fail("An index entry hides worktree changes")
            h, sep, raw = row[2:].partition(b"\t")
            fields = h.split()
            if not sep or len(fields) != 3 or fields[0] not in (b"100644", b"100755") or not OID.fullmatch(fields[1]):
                fail("Unsupported index entry")
            path = validate_path(raw)
            owned_paths.add(path)
        if len(owned_paths) > MAX_PATHS:
            fail("Too many index paths for a bounded replay proof")
        return owned_paths

    def paths(self, oids):
        self.commits(oids)
        trees = tuple(dict.fromkeys(require_oid(self.commit(oid)[0].split(b"\n", 1)[0][5:]) for oid in oids))
        return self.checkout_paths(trees)

    def checkout_paths(self, trees, *, verify_blobs=False, tree_evidence=None):
        # Optional evidence is scoped to this proof and invocation. Callers
        # may consume it in the same phase, not across a permit or a write.
        if tree_evidence is not None and (not verify_blobs or tree_evidence):
            fail("Invalid checkout tree evidence request")
        paths, aliases, folders, attribute_objects, blobs = set(), {}, set(), set(), set()
        count = 0
        for tree in dict.fromkeys(trees):
            listing = records(self.raw(["ls-tree", "-r", "-z", tree, "--"]).stdout)
            count += len(listing)
            entries = {}
            if count > MAX_TOTAL_ENTRIES:
                fail("The replay path proof exceeds its limit")
            for row in listing:
                metadata, sep, raw = row.partition(b"\t")
                fields = metadata.split()
                if not sep or len(fields) != 3 or fields[0] not in (b"100644", b"100755") or fields[1] != b"blob":
                    fail("Submodules, symlinks or special tree modes are not supported")
                if verify_blobs:
                    blobs.add(require_oid(fields[2]))
                path = validate_path(raw)
                if tree_evidence is not None:
                    if path in entries:
                        fail("Duplicate checkout tree path")
                    entries[path] = (fields[0], fields[2])
                parts = path.split("/")
                for n in range(1, len(parts)+1):
                    prefix = "/".join(parts[:n])
                    if aliases.setdefault(prefix.casefold(), prefix) != prefix:
                        fail("Case-colliding paths occur in the replay")
                    if n < len(parts):
                        folders.add(prefix)
                paths.add(path)
                if path.rsplit("/", 1)[-1].lower() == ".gitattributes":
                    attribute_objects.add(require_oid(fields[2]))
                if len(paths) > MAX_PATHS:
                    fail("Too many unique paths for a bounded replay proof")
            if tree_evidence is not None:
                tree_evidence[tree] = entries
        if paths & folders:
            fail("File-directory transitions are not supported in this replay")
        # Historical attributes may become active only at an intermediate
        # checkout. Reject executable transforms or unknown encoding there.
        for oid in attribute_objects:
            data = self.raw(["cat-file", "blob", oid], limit=65536).stdout.lower()
            if b"\0" in data or re.search(rb"(?:^|[\s])(?:[-!]?filter|[-!]?merge|[-!]?working-tree-encoding)(?:[=\s]|$)", data):
                fail("Unverified historical attributes")
        if verify_blobs:
            # Checkout must not trigger lazy retrieval of any candidate blob.
            ordered = sorted(blobs)
            for i in range(0, len(ordered), 4096):
                batch = ordered[i:i+4096]
                result = self.raw(["cat-file", "--batch-check"],
                                  stdin_data=("\n".join(batch)+"\n").encode(),
                                  limit=len(batch)*128).stdout.splitlines()
                if len(result) != len(batch):
                    fail("Incomplete checkout object proof")
                for oid, row in zip(batch, result, strict=True):
                    fields = row.split()
                    if (len(fields) != 3 or fields[0] != oid.encode()
                            or fields[1] != b"blob" or not fields[2].isdigit()):
                        fail("A checkout object is missing or not a blob")
        return paths

    def protect_paths(self, paths, *, tracked=None):
        tracked = self.tracked() if tracked is None else tracked
        root = self.location.worktree.path
        for value in paths | tracked:
            if monotonic() >= self.deadline:
                fail("Replay safety proof exceeded the time limit")
            parts = value.split("/")
            for n in range(1, len(parts)+1):
                prefix = "/".join(parts[:n])
                file = root.joinpath(*parts[:n])
                try:
                    info = file.lstat()
                except FileNotFoundError:
                    break
                if getattr(info, "st_file_attributes", 0) & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0):
                    fail("A path traverses a reparse point")
                if n != len(parts):
                    if not stat.S_ISDIR(info.st_mode):
                        fail("A non-directory obstructs the replay")
                elif not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or prefix not in tracked:
                    fail("An ignored, untracked or non-regular file obstructs the replay")
        if paths or tracked:
            ordered = sorted(paths | tracked)
            raw = self.raw(["check-attr", "-z", "--stdin", "filter", "merge", "working-tree-encoding"],
                           stdin_data=b"\0".join(p.encode() for p in ordered)+b"\0").stdout
            values = records(raw)
            expected = [(p.encode(), a) for p in ordered for a in (b"filter", b"merge", b"working-tree-encoding")]
            if len(values) != len(expected)*3:
                fail("Incomplete attribute results")
            for i, (path, attr) in enumerate(expected):
                p, a, value = values[3*i:3*i+3]
                if (p, a) != (path, attr) or value not in (b"unspecified", b"unset"):
                    fail("An unverified attribute applies to a replay path")
        return hashlib.sha256("\0".join(sorted(paths)).encode()).hexdigest()

    def clean(self, paths, *, include_untracked=True):
        # Even read-only status may execute a configured clean filter for a
        # changed tracked file (e.g. same size, changed mtime), or descend
        # into a gitlink. Every independent cleanliness check therefore
        # proves current/target physical paths, actual index modes and live
        # attributes FIRST. Do not retain this proof across a later guard.
        path_digest = self.protect_paths(paths)
        status = self.raw(["status", "--porcelain=v1", "-z",
                           "--untracked-files=normal" if include_untracked else "--untracked-files=no",
                           "--ignore-submodules=none"]).stdout
        if status:
            fail("The working tree and index must be clean")
        return path_digest

    def verify_again(self):
        if self._read_location() != self.location or self._config() != self.config:
            fail("Physical repository or effective config changed")
        self._hooks()
        self._storage()
