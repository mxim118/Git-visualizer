"""Manual checkout Bisect. Never execute a log, test program or arbitrary term."""
from dataclasses import replace
import hashlib
import json
from pathlib import Path
import re

from git_visualizer.domain.models.bisect import BisectMark, BisectPhase, BisectPreview, BisectState
from git_visualizer.infrastructure.git.bisect_markers import (
    BISECT_FILES, BISECT_MARKERS, BISECT_REFS, found_markers, marker_paths,
)
from git_visualizer.infrastructure.git.git_errors import GitError
from git_visualizer.infrastructure.git.rebase_state import _scalar
from git_visualizer.infrastructure.git.replay_receipt import Receipt, _check_path
from git_visualizer.infrastructure.git.replay_safety import (
    ReplaySafety, fail, local_environment, require_oid, validate_path,
)
from git_visualizer.infrastructure.git.repository_location import read_location, read_replay_location
from git_visualizer.infrastructure.git.snapshot import LocalObjectReader
from git_visualizer.infrastructure.git.local_refresh_reader import records

MAX_GRAPH = 10000
MAX_GOODS = 256  # bounded Windows argv
MAX_MARKS = 2048
MAX_RESULT = 1000
MAX_LOG = 2 * 1024 * 1024
_PREFIX = ("-c", "submodule.recurse=false", "-c", "gc.auto=0",
           "-c", "maintenance.auto=false", "-c", "rerere.enabled=false")
_REQUIRED = {"BISECT_START", "BISECT_LOG", "BISECT_TERMS", "BISECT_NAMES",
             "BISECT_ANCESTORS_OK", BISECT_REFS}


def _digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def _oid(value):
    if not isinstance(value, str):
        raise ValueError("Invalid commit identity")
    return require_oid(value.encode("ascii"))


class BisectSafety(ReplaySafety):
    def __init__(self, runner, path, *, timeout=30, capture_refs=False):
        self._capture_storage_refs = capture_refs
        self._storage_refs = None
        try:
            super().__init__(runner, path, timeout=timeout)
        finally:
            self._capture_storage_refs = False

    def _verify_replaced_history(self):
        if self._capture_storage_refs:
            # At the same fresh storage boundary, prove all refs including
            # refs/replace. Reuse these exact rows only as the initial
            # listing of this proof; the end-of-proof listing stays fresh.
            self._storage_refs = self.refs_snapshot()
        else:
            super()._verify_replaced_history()

    def take_storage_refs(self):
        refs, self._storage_refs = self._storage_refs, None
        if refs is None:
            fail("No same-phase reference proof")
        return refs

    def verify_again_with_refs(self):
        self._capture_storage_refs = True
        try:
            self.verify_again()
            return self.take_storage_refs()
        finally:
            self._capture_storage_refs = False
            self._storage_refs = None

    def _read_prefix(self, timeout):
        # The stronger Bisect proof independently resolves the actual object
        # directory, rejects all promisor configuration, alternates, grafts,
        # shallow stores and replacement refs before object reads. No need
        # for the generic reader to query those same mutable inputs separately.
        return LocalObjectReader.no_lazy_prefix(self.runner, self.path, min(timeout, 30))

    def _read_location(self):
        return read_replay_location(self.runner, self.path)

    def _config(self):
        names = self._config_names()
        groups = (b"core", b"rebase", b"rerere", b"merge", b"filter", b"commit", b"submodule",
                  b"extensions", b"notes", b"gc", b"maintenance", b"sequence", b"gpg", b"user", b"i18n")
        bisect_groups = (b"diff", b"bisect", b"checkout", b"pager")
        pattern = r"^(" + b"|".join((*groups, *bisect_groups)).decode("ascii") + r")[.]"
        combined = self.raw(["config", "--null", "--get-regexp", pattern], check=False, limit=2*1024**2)
        if (combined.returncode not in (0, 1)
                or combined.returncode == 1 and combined.stdout):
            fail("Cannot verify effective Bisect configuration")
        # Git -z emits key, optional newline/value, NUL. Keep the exact bytes
        # and occurrence order of each prior regex (including multiline/empty
        # values and duplicate keys), so old receipts keep the same digest.
        base, details = bytearray(), bytearray()
        for row in records(combined.stdout):
            group = row.split(b"\n", 1)[0].split(b".", 1)[0]
            target = base if group in groups else details if group in bisect_groups else None
            if target is None:
                fail("Unverified Bisect configuration entry")
            target.extend(row + b"\0")
        if len(base) > 1024**2 or len(details) > 1024**2:
            fail("Oversized effective Bisect configuration")
        prior = super()._config(names=names, values=bytes(base))
        for raw in names:
            key = raw.decode("utf-8").lower()
            if (key.startswith(("bisect.", "checkout.", "pager."))
                    or key == "alias.bisect"
                    or key.startswith("diff.") and key.endswith((".command", ".textconv"))):
                fail("Unverified Bisect or checkout configuration")
        return _digest([prior, hashlib.sha256(details).hexdigest()])

    def markers(self):
        found = super().markers()
        # A detached Bisect must not make an older ambiguous REBASE_HEAD
        # appear to be a concurrent Rebase. Require no such leftover marker
        # before start rather than deleting it or guessing its ownership.
        try:
            _check_path(self.location.git_dir.path/"REBASE_HEAD")
        except FileNotFoundError:
            return found
        return (*found, "REBASE_HEAD")

    def refs_snapshot(self):
        """One bounded, exact listing for the origin, Bisect and foreign refs.

        The caller passes the immutable rows explicitly within one proof,
        never stores them on the safety object or across a control boundary.
        """
        raw = self.raw(["for-each-ref", "--format=%(refname)%00%(objectname)%00%(symref)"]).stdout
        if raw and not raw.endswith(b"\n"):
            fail("Incomplete reference listing")
        rows = tuple(raw.splitlines())
        names = set()
        for row in rows:
            fields = row.split(b"\0")
            if (len(fields) != 3 or not fields[0].startswith(b"refs/")
                    or fields[0] in names):
                fail("Unverified reference listing")
            if fields[0] == b"refs/replace" or fields[0].startswith(b"refs/replace/"):
                fail("Replaced history is unsupported")
            require_oid(fields[1])
            names.add(fields[0])
        return rows

    @staticmethod
    def foreign_refs(refs):
        return hashlib.sha256(b"\n".join(row for row in refs
                                        if not row.startswith(b"refs/bisect/"))).hexdigest()

    def origin(self, branch, refs):
        self.verify_branch_storage(branch)
        matches = [row.split(b"\0") for row in refs if row.split(b"\0", 1)[0] == branch.encode()]
        if not matches:
            return None, False
        if len(matches) != 1 or sum(len(value) + 1 for value in matches[0]) > 65536:
            fail("Ambiguous original branch")
        _, oid, sym = matches[0]
        return require_oid(oid), not sym

    def branch_available(self, branch):
        """Ref cannot be checked out in a different physical worktree."""
        root = self.location.common_dir.path
        current = self.location.git_dir.path
        dirs = [root]
        worktrees = root / "worktrees"
        try:
            _check_path(worktrees, directory=True)
        except FileNotFoundError:
            pass
        else:
            for d in worktrees.iterdir():
                _check_path(d, directory=True)
                dirs.append(d)
        for directory in dirs:
            if directory == current:
                continue
            if _scalar(directory / "HEAD") == "ref: " + branch:
                fail("The original branch is checked out in another worktree")

    def graph(self, bad, goods, *, initial=False):
        if not goods or len(goods) > MAX_GOODS:
            fail("Bisect good-boundary safety limit exceeded")
        _oid(bad)
        for good in goods:
            _oid(good)
            bases = self.raw(["merge-base", "--all", bad, good], check=False, limit=4096)
            if bases.returncode or len(bases.stdout.splitlines()) != 1:
                fail("The good/bad graph has no verified unique merge base")
            base = require_oid(bases.stdout.strip())
            if initial and base != good:
                fail("The known good commit must be an ancestor of bad")
        raw = self.raw(["rev-list", "--topo-order", "--parents", f"--max-count={MAX_GRAPH+1}",
                        bad, "--not", *goods, "--"], limit=8*1024**2).stdout
        graph = parse_graph(raw, bad)
        if initial:
            # Every possible checkout/merge base is inside this range or
            # the selected common good boundary. Do not silently search a
            # side history that forked before the owner's good boundary.
            reached = {goods[0]}
            for oid, parents in reversed(tuple(graph.items())):
                if any(p in reached for p in parents):
                    reached.add(oid)
            if not graph.keys() <= reached:
                fail("Select a common good ancestor of all candidate commits")
        return graph

    def trees(self, graph, bad, good, original):
        command = ["log", "--no-notes", "--no-show-signature", "--format=%H%x00%T",
                   "--no-patch", f"--max-count={MAX_GRAPH+1}"]
        raw = self.raw([*command, bad, "--not", good, "--"], limit=2*1024**2).stdout
        rows = parse_trees(raw)
        if set(rows) != set(graph):
            fail("Candidate trees do not match the verified graph")
        extra = self.raw([*command, "--no-walk=unsorted", good, original, "--"], limit=4096).stdout
        additional = parse_trees(extra)
        if set(additional) != {good, original}:
            fail("Original checkout tree cannot be verified")
        return tuple(dict.fromkeys((*rows.values(), *additional.values())))


def parse_graph(raw, bad):
    graph = {}
    if not raw or not raw.endswith(b"\n"):
        fail("Empty or incomplete Bisect graph")
    for line in raw.splitlines():
        fields = line.split()
        if not fields:
            fail("Unexpected graph row")
        oid = require_oid(fields[0])
        if oid in graph or len(graph) >= MAX_GRAPH:
            fail("Bisect checkout graph exceeds its bounded proof")
        graph[oid] = tuple(require_oid(p) for p in fields[1:])
    if next(iter(graph)) != bad:
        fail("Invalid bad boundary")
    positions = {oid: i for i, oid in enumerate(graph)}
    if any(p in positions and positions[p] <= positions[oid] for oid, parents in graph.items() for p in parents):
        fail("Candidate graph is not in verified topological order")
    seen, todo = set(), [bad]
    while todo:
        oid = todo.pop()
        if oid in seen or oid not in graph:
            continue
        seen.add(oid)
        todo.extend(graph[oid])
    if seen != set(graph):
        fail("Disconnected Bisect candidate graph")
    return graph


def parse_trees(raw):
    result = {}
    if not raw.endswith(b"\n"):
        fail("Incomplete tree list")
    for row in raw.splitlines():
        fields = row.split(b"\0")
        if len(fields) != 2:
            fail("Invalid tree list")
        oid, tree = map(require_oid, fields)
        if oid in result:
            fail("Duplicate tree evidence")
        result[oid] = tree
    return result


def _boundaries(data, marks):
    bad, goods, skips = _oid(data["bad"]), {_oid(data["good"])}, set()
    for action, oid in marks:
        oid = _oid(oid)
        if oid in goods or oid in skips or oid == bad:
            fail("Duplicate or incompatible Bisect mark")
        if action == "good":
            goods.add(oid)
        elif action == "bad":
            bad = oid
        elif action == "skip":
            skips.add(oid)
        else:
            fail("Unknown Bisect mark")
    return bad, tuple(sorted(goods)), tuple(sorted(skips))


def _refs_expected(bad, goods, skips):
    return {"bad": bad, **{"good-"+oid: oid for oid in goods}, **{"skip-"+oid: oid for oid in skips}}


def parse_log(raw, initial_bad, initial_good, marks):
    """Match only data rows to approved fixed commands. Never execute the log."""
    if len(raw) > MAX_LOG or not raw.endswith(b"\n") or b"\0" in raw:
        fail("Unverified Bisect log")
    wanted = [f"git bisect start '{initial_bad}' '{initial_good}' '--'".encode()]
    wanted.extend(f"git bisect {action} {oid}".encode() for action, oid in marks)
    actual = [line for line in raw.split(b"\n") if line and not line.startswith(b"#")]
    if actual != wanted:
        fail("Bisect log differs from the approved sequence")
    first = re.findall(rb"(?m)^# first (?:'bad'|bad) commit: \[([0-9a-f]{40})\](?: |$)", raw)
    possible = re.findall(rb"(?m)^# possible first (?:'bad'|bad) commit: \[([0-9a-f]{40})\](?: |$)", raw)
    skip_notice = raw.split(b"\n").count(b"# only skipped commits left to test")
    if len(first) > 1 or len(set(possible)) != len(possible) or skip_notice > 1 or first and possible:
        fail("Conflicting Bisect terminal evidence")
    return (require_oid(first[0]) if first else None,
            frozenset(require_oid(oid) for oid in possible), bool(skip_notice))


def _marker_bytes(path, limit=8192):
    _check_path(path)
    with path.open("rb") as f:
        value = f.read(limit+1)
    if len(value) > limit:
        fail("Oversized Bisect marker")
    return value


class Bisect:
    def __init__(self, runner, path):
        self.runner, self.path = runner, path

    def _prepare(self, good, bad, *, timeout=30):
        if _oid(good) == _oid(bad):
            fail("Good and bad commits must be different")
        proof = BisectSafety(self.runner, self.path, timeout=timeout)
        if proof.markers():
            fail("Another Git operation is active")
        receipt = Receipt(proof.location, purpose="bisect")
        if receipt.read() is not None or Receipt(proof.location).read() is not None:
            fail("An earlier owned session requires reconciliation")
        branch, original = proof.branch(), proof.head()
        proof.branch_available(branch)
        graph = proof.graph(bad, (good,), initial=True)
        paths = proof.checkout_paths(proof.trees(graph, bad, good, original), verify_blobs=True)
        path_hash = proof.clean(paths)
        refs = proof.foreign_refs(proof.refs_snapshot())
        fingerprint = _digest([proof.config, refs, path_hash, tuple(sorted(graph)), branch, original, good, bad])
        preview = BisectPreview(location=proof.location, branch=branch, original_head=original,
                                good=good, bad=bad, count=len(graph), fingerprint=fingerprint)
        return proof, receipt, preview, paths, graph, refs

    def preview(self, good, bad, *, timeout=30):
        return self._prepare(good, bad, timeout=timeout)[2]

    def _validate_data(self, data):
        if data.get("purpose") != "bisect":
            fail("Unverified Bisect receipt purpose")
        branch = data["branch"]
        if not isinstance(branch, str) or not branch.startswith("refs/heads/"):
            fail("Invalid original branch")
        validate_path(branch.encode())
        for key in ("original", "good", "bad"):
            _oid(data[key])
        paths, graph, marks = data["paths"], data["graph"], data["marks"]
        if (not isinstance(paths, list) or not isinstance(graph, list) or not isinstance(marks, list)
                or len(paths) > 10000 or len(graph) > MAX_GRAPH or len(marks) > MAX_MARKS):
            fail("Invalid or oversized Bisect receipt")
        for path in paths:
            if validate_path(path.encode()) != path:
                fail("Invalid checkout path evidence")
        for oid in graph:
            _oid(oid)
        if len(set(graph)) != len(graph) or data["bad"] not in graph:
            fail("Invalid candidate range evidence")
        original_range = set(graph)
        for mark in marks:
            if not isinstance(mark, list) or len(mark) != 2 or mark[1] not in original_range:
                fail("Invalid approved mark evidence")
        _boundaries(data, marks)
        return branch

    def _native_refs(self, proof, refs):
        gitdir = proof.location.git_dir.path
        proof._metadata_path(gitdir, BISECT_REFS, directory=True)
        path = gitdir / BISECT_REFS
        rows = tuple(row for row in refs if row.startswith(b"refs/bisect/"))
        if sum(len(row) + 1 for row in rows) > 1024**2:
            fail("Oversized Bisect refs")
        result = {}
        for row in rows:
            parts = row.split(b"\0")
            if len(parts) != 3 or not parts[0].startswith(b"refs/bisect/") or parts[2]:
                fail("Unverified Bisect ref")
            name = parts[0][len(b"refs/bisect/"):].decode("ascii")
            oid = require_oid(parts[1])
            if (name != "bad" and name not in ("good-"+oid, "skip-"+oid)) or name in result:
                fail("Unexpected Bisect term or ref")
            if _marker_bytes(path/name, 128) != oid.encode()+b"\n":
                fail("Bisect ref does not match physical metadata")
            result[name] = oid
        if path.exists() and {p.name for p in path.iterdir()} != set(result):
            fail("Unexpected or locked Bisect reference")
        return result

    def _marker_proof(self, proof, data, marks, refs):
        gitdir = proof.location.git_dir.path
        paths = marker_paths(gitdir)
        present = set(proof.markers())
        if not _REQUIRED <= present or present - _REQUIRED - {"BISECT_EXPECTED_REV"}:
            fail("Incomplete or external Bisect markers")
        names = ("BISECT_START", BISECT_REFS)
        raw = proof.raw(["rev-parse", "--git-path", names[0], "--git-path", names[1]],
                        limit=2*65536).stdout
        rows = raw[:-1].split(b"\n") if raw.endswith(b"\n") else ()
        if len(rows) != len(names):
            # A directory can contain LF on POSIX. Retain the single-path
            # proof when the batch cannot be split without ambiguity.
            individual = [proof.raw(["rev-parse", "--git-path", name], limit=65536).stdout
                          for name in names]
            if any(not value.endswith(b"\n") for value in individual):
                fail("Incomplete Bisect metadata location")
            rows = [value[:-1] for value in individual]
        for name, row in zip(names, rows, strict=True):
            if not row or len(row)+1 > 65536 or b"\0" in row:
                fail("Incomplete Bisect metadata location")
            location = self.path / Path(row.removesuffix(b"\r").decode("utf-8"))
            if location.resolve(strict=True) != paths[name]:
                fail("Bisect markers are not worktree-local")
        values = {name: _marker_bytes(paths[name], MAX_LOG if name == "BISECT_LOG" else 8192)
                  for name in present if name != BISECT_REFS}
        if (values["BISECT_START"] != data["branch"][len("refs/heads/"):].encode()+b"\n"
                or values["BISECT_NAMES"] != b"\n" or values["BISECT_TERMS"] != b"bad\ngood\n"
                or values["BISECT_ANCESTORS_OK"] != b""):
            fail("Nonstandard or changed Bisect configuration")
        bad, goods, skips = _boundaries(data, marks)
        native_refs = self._native_refs(proof, refs)
        if native_refs != _refs_expected(bad, goods, skips):
            fail("Bisect refs differ from approved marks")
        first, possible, exhausted = parse_log(values["BISECT_LOG"], data["bad"], data["good"], marks)
        graph = proof.graph(bad, goods)
        if not set(graph) <= set(data["graph"]):
            fail("Bisect candidates escaped the approved checkout range")
        head = proof.head()
        physical_head = _scalar(gitdir/"HEAD")
        expected = values.get("BISECT_EXPECTED_REV")
        available = set(graph) - set(skips) - {bad}
        found = None
        possibilities = ()
        if len(graph) == 1:
            if first != bad or possible or exhausted:
                fail("The unique graph result lacks consistent native phase evidence")
            phase, found = BisectPhase.FOUND, bad
        elif not available:
            if first or not exhausted or possible != set(graph):
                fail("The skipped candidates cannot be reconciled")
            phase = BisectPhase.AMBIGUOUS if len(graph) <= MAX_RESULT else BisectPhase.LIMIT
            possibilities = tuple(sorted(graph))[:100] if phase is BisectPhase.AMBIGUOUS else ()
        else:
            if first or possible or exhausted or head not in available:
                fail("The checked-out candidate does not match the proven graph")
            phase = BisectPhase.CANDIDATE
        if expected is None:
            if marks or phase is not BisectPhase.FOUND or physical_head != "ref: "+data["branch"] or head != data["original"]:
                fail("Missing native candidate identity")
        elif expected != head.encode()+b"\n" or physical_head != head:
            fail("The active candidate has changed")
        elif phase is not BisectPhase.CANDIDATE and (not marks or head != marks[-1][1]):
            fail("The terminal checkout is not the last approved candidate")
        stamp = _digest([head, physical_head, native_refs, {k: hashlib.sha256(v).hexdigest()
                                                    for k,v in values.items()}, phase.value])
        state = BisectState(phase=phase, branch=data["branch"], original_head=data["original"],
                            current_origin=data["original"], candidate=head, bad=bad,
                            good_count=len(goods), skip_count=len(skips), remaining=len(graph),
                            possibilities=possibilities, found=found)
        return state, stamp

    def _original_context(self, proof, data, refs):
        return (proof.head() == data["original"]
                and _scalar(proof.location.git_dir.path/"HEAD") == "ref: "+data["branch"]
                and proof.origin(data["branch"], refs) == (data["original"], True))

    def _no_native(self, proof, refs):
        return not proof.markers() and not self._native_refs(proof, refs)

    def _auto_result(self, proof, data, refs):
        if (data["marks"] or not self._no_native(proof, refs) or not self._original_context(proof, data, refs)
                or set(proof.graph(data["bad"], (data["good"],))) != {data["bad"]}):
            fail("The native immediate result cannot be proven")
        return BisectState(phase=BisectPhase.FOUND, branch=data["branch"], original_head=data["original"],
                           current_origin=data["original"], candidate=data["original"], bad=data["bad"],
                           found=data["bad"], good_count=1, remaining=1, native_active=False), _digest(
                               [data["original"], data["branch"], data["bad"], "native-completed"])

    def _resolve(self, proof, data, refs, foreign):
        self._validate_data(data)
        origin, valid = proof.origin(data["branch"], refs)
        if not valid or origin != data["original"]:
            return BisectState(phase=BisectPhase.CHANGED, branch=data["branch"], original_head=data["original"],
                               current_origin=origin, reason="origin-changed"), None, data["marks"]
        if proof.config != data["config"]:
            fail("The Bisect configuration has changed")
        proof.branch_available(data["branch"])
        pending = data.get("pending")
        if pending and pending.get("foreign") != foreign:
            fail("Foreign refs changed during a pending Bisect transition")
        marks = data["marks"]
        if pending:
            action, oid = pending["action"], pending.get("oid")
            rc = pending.get("rc")
            if action == "reset" and self._no_native(proof, refs) and self._original_context(proof, data, refs):
                # Native reset completed after an explicitly confirmed finish.
                proof.clean(set(data["paths"]))
                return BisectState(phase=BisectPhase.FINISHED, branch=data["branch"],
                                  original_head=data["original"], current_origin=origin,
                                  native_active=False), None, marks
            if action == "start" and self._no_native(proof, refs):
                if rc != 0:
                    fail("Missing native Bisect start evidence")
                proof.clean(set(data["paths"]))
                state, stamp = self._auto_result(proof, data, refs)
                return state, stamp, marks
            tried = marks+[ [action, oid] ] if action in ("good","bad","skip") else marks
            if action not in ("start","reset","good","bad","skip"):
                fail("Unknown pending Bisect action")
            if action in ("good","bad","skip") and (oid not in data["graph"] or len(tried)>MAX_MARKS):
                fail("Unverified pending mark")
            try:
                state, stamp = self._marker_proof(proof, data, tried, refs)
                if action == "reset" and stamp != data.get("stamp"):
                    fail("Bisect changed during return")
            except (GitError, ValueError, OSError):
                # A child which never applied its approved mark may have left
                # the exact previous phase alone. No automatic retry.
                if action not in ("good","bad","skip") or rc == 2:
                    raise
                state, stamp = self._marker_proof(proof, data, marks, refs)
                if stamp != data.get("stamp"):
                    raise
                tried = marks
            if rc == 2 and state.phase not in (BisectPhase.AMBIGUOUS, BisectPhase.LIMIT):
                fail("Native return code 2 is not a proven skipped-candidate exhaustion")
            return state, stamp, tried
        if data.get("phase") == "auto":
            state, stamp = self._auto_result(proof, data, refs)
        else:
            if self._no_native(proof, refs) and self._original_context(proof, data, refs):
                # An external reset already restored the exact saved checkout.
                # This is receipt reconciliation, not a new native reset.
                proof.clean(set(data["paths"]))
                return BisectState(phase=BisectPhase.FINISHED, branch=data["branch"],
                                  original_head=data["original"], current_origin=origin,
                                  native_active=False), None, marks
            state, stamp = self._marker_proof(proof, data, marks, refs)
        if stamp != data.get("stamp"):
            fail("The approved Bisect phase changed outside the application")
        return state, stamp, marks

    def _read_owned(self, proof, data, *, initial_refs=None):
        refs = proof.refs_snapshot() if initial_refs is None else initial_refs
        foreign = proof.foreign_refs(refs)
        state, stamp, marks = self._resolve(proof, data, refs, foreign)
        # Recheck the complete ref listing after the phase/graph reads, so
        # receipt reconciliation and an enabled UI cannot mix two ref states.
        if proof.refs_snapshot() != refs:
            fail("The Bisect refs changed during proof")
        if state.phase not in (BisectPhase.CHANGED, BisectPhase.FINISHED):
            state = replace(state, evidence=_digest([data["nonce"], stamp, marks, proof.config, foreign]))
        return state, stamp, marks, foreign

    def _changed(self, data, proof=None):
        origin = None
        try:
            if proof is not None:
                origin, _ = proof.origin(data["branch"], proof.refs_snapshot())
        except (GitError, ValueError, OSError):
            pass
        return BisectState(phase=BisectPhase.CHANGED, branch=data.get("branch",""),
                           original_head=data.get("original",""), current_origin=origin,
                           reason="state-changed")

    def owned_state(self, *, location=None, on_protected=None):
        """Read a proven owned phase or no write permission for unknown data."""
        receipt = Receipt(location or read_location(self.runner, self.path), purpose="bisect")
        data = receipt.read()
        if data is None:
            return None
        if on_protected is not None:
            # Even after successful receipt-only reconciliation returns
            # None, this operation's subsequent automatic status is protected.
            on_protected()
        proof = None
        try:
            proof = BisectSafety(self.runner, self.path, capture_refs=True)
            if proof.location != receipt.location:
                fail("The physical Bisect receipt location changed")
            state, _, _, _ = self._read_owned(proof, data, initial_refs=proof.take_storage_refs())
            if state.phase is BisectPhase.FINISHED:
                receipt.remove(data)
                return None
            return state
        except (GitError, ValueError, OSError, TypeError, KeyError, UnicodeError):
            return self._changed(data, proof)

    def _settle(self, receipt, data, state, stamp, marks):
        if receipt.read() != data:
            fail("The Bisect receipt changed")
        if state.phase is BisectPhase.FINISHED:
            receipt.remove(data)
            return
        if state.phase is BisectPhase.CHANGED:
            fail("The Bisect state has changed")
        settled = dict(data, pending=None, marks=marks, stamp=stamp,
                       phase="active" if state.native_active else "auto")
        receipt.write(settled)

    def _run(self, receipt, data, args, *, timeout):
        # The receipt is durable before Git starts. Revalidate under the same
        # shared reservation after recording it and before launching the child.
        try:
            proof = BisectSafety(self.runner, self.path, capture_refs=True)
            action = data["pending"]["action"]
            refs = proof.take_storage_refs()
            if (proof.location != receipt.location or receipt.read() != data
                    or proof.config != data["config"]
                    or proof.foreign_refs(refs) != data["pending"]["foreign"]
                    or proof.origin(data["branch"], refs) != (data["original"], True)):
                fail("The Bisect context changed before launch")
            proof.branch_available(data["branch"])
            # Initial approved phase was proved before the receipt write.
            # Only read paths/config here; no intermediate mutation needs an
            # additional full graph/marker proof. Resolve it freshly at the
            # independent, late launch boundary after the path checks.
            proof.clean(set(data["paths"]))
            refs = proof.verify_again_with_refs()
            if (proof.foreign_refs(refs) != data["pending"]["foreign"]
                    or proof.origin(data["branch"], refs) != (data["original"], True)):
                fail("The Bisect context changed at launch")
            proof.branch_available(data["branch"])
            if action == "start":
                if (Receipt(proof.location).read() is not None
                        or not self._no_native(proof, refs)
                        or not self._original_context(proof, data, refs)):
                    fail("The selected starting checkout changed at launch")
            elif self._marker_proof(proof, data, data["marks"], refs)[1] != data["stamp"]:
                fail("The Bisect candidate changed at launch")
            proof.clean(set(data["paths"]))
            # Fresh ref listing after the full graph/status proof: compare
            # every native and foreign ref, not only the foreign hash.
            if receipt.read() != data or proof.refs_snapshot() != refs:
                fail("The Bisect context changed at the launch boundary")
        except (GitError, ValueError, OSError):
            # No child was launched; withdraw only this exact pending approval.
            if receipt.read() == data:
                if data["pending"]["action"] == "start":
                    receipt.remove(data)
                else:
                    receipt.write(dict(data, pending=None))
            raise
        rc = None
        error = None
        try:
            result = self.runner.run_bytes([*_PREFIX, "bisect", *args], cwd=self.path,
                                          timeout=timeout, max_bytes=MAX_LOG, check=False,
                                          read_only=False, environment=local_environment())
            rc = result.returncode
        except GitError as exc:
            error = exc
        if receipt.read() != data:
            fail("The Bisect receipt changed while Git was running")
        if rc is not None:
            data = dict(data, pending=dict(data["pending"], rc=rc))
            receipt.write(data)
        proof = BisectSafety(self.runner, self.path, capture_refs=True)
        if proof.location != receipt.location:
            fail("The physical Bisect receipt location changed")
        state, stamp, marks, _ = self._read_owned(proof, data, initial_refs=proof.take_storage_refs())
        self._settle(receipt, data, state, stamp, marks)
        if error is not None:
            raise error
        if rc != 0 and not (rc == 2 and state.phase in (BisectPhase.AMBIGUOUS, BisectPhase.LIMIT)):
            fail("Native Bisect returned an error; verify the reconciled state")
        return state

    def start(self, preview, *, timeout=120):
        proof, receipt, actual, paths, graph, refs = self._prepare(preview.good, preview.bad)
        if actual != preview:
            fail("The confirmed Bisect preview changed")
        # The approved preview has just been independently re-proved in
        # _prepare. Receipt creation is not a Git mutation; the actual child
        # is still protected by the independent fresh late proof in _run.
        data = receipt.create(purpose="bisect", branch=preview.branch, original=preview.original_head,
                              good=preview.good, bad=preview.bad, config=proof.config, graph=sorted(graph),
                              paths=sorted(paths), marks=[], stamp=None, pending={"action":"start","foreign":refs})
        return self._run(receipt, data, ["start", preview.bad, preview.good, "--"], timeout=timeout)

    def _guard(self, expected, *, mark=None):
        proof = BisectSafety(self.runner, self.path, capture_refs=True)
        receipt = Receipt(proof.location, purpose="bisect")
        data = receipt.read()
        if data is None:
            fail("No owned Bisect receipt")
        live, stamp, marks, foreign = self._read_owned(proof, data, initial_refs=proof.take_storage_refs())
        if expected != live or not (live.can_mark if mark is not None else live.can_finish):
            fail("The confirmed Bisect state is no longer actionable")
        if mark is not None:
            if not isinstance(mark, BisectMark) or len(marks) >= MAX_MARKS:
                fail("Bisect mark safety limit exceeded")
            if mark is BisectMark.GOOD and live.good_count >= MAX_GOODS:
                fail("Bisect good-boundary safety limit exceeded")
        proof.clean(set(data["paths"]))
        if receipt.read() != data:
            fail("The Bisect receipt changed before the checkout")
        # Native transitions always repeat the entire late proof in _run,
        # after committing the pending private receipt, and reconcile after
        # the child. Receipt-only recovery/auto-finish gets its own late
        # proof here, because neither case necessarily launches a child.
        if data.get("pending") or not live.native_active:
            initial_refs = proof.verify_again_with_refs()
            again, new_stamp, _, fresh_foreign = self._read_owned(proof, data, initial_refs=initial_refs)
            proof.clean(set(data["paths"]))
            if again != live or new_stamp != stamp or fresh_foreign != foreign or receipt.read() != data:
                fail("The Bisect phase changed before the checkout")
        if data.get("pending"):
            self._settle(receipt, data, live, stamp, marks)
            data = receipt.read()
        return proof, receipt, data, live, foreign

    def mark(self, mark, expected, *, timeout=120):
        if not isinstance(mark, BisectMark):
            fail("Unknown Bisect mark")
        proof, receipt, data, live, foreign = self._guard(expected, mark=mark)
        data = dict(data, pending={"action": mark.value, "oid": live.candidate, "foreign":foreign})
        receipt.write(data)
        return self._run(receipt, data, [mark.value, live.candidate], timeout=timeout)

    def finish(self, expected, *, timeout=120):
        proof, receipt, data, live, foreign = self._guard(expected)
        if not live.native_active:
            # MinGit 2.23 automatically closes an immediately unique search.
            # No native reset is necessary or allowed in this state.
            refs = proof.refs_snapshot()
            if not self._original_context(proof, data, refs) or not self._no_native(proof, refs):
                fail("Original Bisect checkout changed")
            receipt.remove(data)
            return replace(live, phase=BisectPhase.FINISHED, native_active=False)
        data = dict(data, pending={"action":"reset","foreign":foreign})
        receipt.write(data)
        return self._run(receipt, data, ["reset"], timeout=timeout)
