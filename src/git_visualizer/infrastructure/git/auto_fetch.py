"""Fail-closed preflight for opt-in, tracking-only automatic Fetch.

The only transported operation is the explicitly bounded Fetch argv. All
evidence readers use the same local-only environment and bounded raw protocols.
Neither configured URLs, config data nor error output enter persisted evidence.
"""
from collections import defaultdict
from dataclasses import dataclass, field
import hashlib
import os
from pathlib import Path
import re
from urllib.parse import unquote, urlsplit

from git_visualizer.domain.models.auto_fetch import AutoFetchEvidence, valid_fetch_remote
from git_visualizer.domain.models.lease import valid_ref_part
from git_visualizer.infrastructure.git.git_errors import (
    GitAutoFetchDeferred, GitAutoFetchUnavailable, GitError, GitTimeoutError,
)
from git_visualizer.infrastructure.git.repository_location import directory_identity


_MAX_CONFIG = 1024 * 1024
_MAX_REFS = 32 * 1024 * 1024
_OID = re.compile(rb"[0-9a-f]{40}(?:[0-9a-f]{24})?")
_REMOTE_KEY = re.compile(r"remote\.(.+)\.([a-z0-9]+)")
_FETCH_MAP = r"^remote\..*\.fetch$"
_REF_FORMAT = "--format=%(refname)%00%(objectname)%00%(symref)"
_REMOTE_OPTIONS = frozenset({
    "url", "pushurl", "fetch", "push", "mirror", "tagopt", "prune", "prunetags",
    "skipdefaultupdate", "skipfetchall",
})
_FETCH_OPTIONS = frozenset({
    "prune", "prunetags", "recursesubmodules", "writecommitgraph", "parallel",
    "showforcedupdates", "output", "negotiationalgorithm", "fsckobjects",
})
_UNSAFE_CORE = frozenset({
    "core.hookspath", "core.askpass", "core.sshcommand", "core.gitproxy",
    "core.alternaterefscommand", "core.alternaterefsprefixes", "core.fsmonitor",
    "core.worktree", "core.attributesfile",
})
_SAFE_HTTP = frozenset({
    "http.sslbackend", "http.sslcainfo", "http.sslverify", "http.schannelusesslcainfo",
    "http.schannelcheckrevoke", "http.followredirects", "http.version",
})
_RELEVANT = (
    r"^(remote\..*\.(fetch|mirror|tagopt|prune|prunetags|skipdefaultupdate|skipfetchall)"
    r"|url\..*\.(insteadof|pushinsteadof)|fetch\..*|protocol(\..*)?\.allow"
    r"|core\.(repositoryformatversion|bare|logallrefupdates|multipackindex)"
    r"|extensions\..*|gc\.auto|maintenance\.auto|submodule\.recurse|transfer\..*)$"
)
_DANGEROUS_ENV = frozenset({
    "GIT_DIR", "GIT_WORK_TREE", "GIT_COMMON_DIR", "GIT_INDEX_FILE",
    "GIT_OBJECT_DIRECTORY", "GIT_ALTERNATE_OBJECT_DIRECTORIES", "GIT_CONFIG",
    "GIT_CONFIG_COUNT", "GIT_CONFIG_PARAMETERS", "GIT_EXEC_PATH",
    "GIT_NAMESPACE", "GIT_QUARANTINE_PATH", "GIT_REPLACE_REF_BASE",
    "GIT_PROXY_COMMAND", "GIT_SSH", "GIT_SSH_COMMAND", "GIT_EXTERNAL_DIFF",
    "GIT_TEMPLATE_DIR", "GIT_ATTR_SOURCE", "GIT_SHALLOW_FILE", "GIT_TEST_ASSUME_DIFFERENT_OWNER",
})


def _refuse():
    raise GitAutoFetchUnavailable("Automatic Fetch is not proven safe; use manual Fetch")


def _text(raw):
    try:
        value = raw.decode("utf-8", errors="strict")
    except UnicodeError:
        _refuse()
    if any(ord(c) < 32 or ord(c) == 127 for c in value):
        _refuse()
    return value


def _nul_records(data):
    if not data:
        return ()
    if not data.endswith(b"\0"):
        _refuse()
    return tuple(data[:-1].split(b"\0"))


def _config_pairs(data):
    pairs = []
    for row in _nul_records(data):
        key, sep, value = row.partition(b"\n")
        if not sep or not key:
            _refuse()
        pairs.append((_text(key), _text(value)))
    return tuple(pairs)


def _mapping(remote):
    return f"+refs/heads/*:refs/remotes/{remote}/*"


def tracking_fetch_arguments(remote):
    if not valid_fetch_remote(remote):
        _refuse()
    return [
        "-c", "fetch.writeCommitGraph=false", "-c", "maintenance.auto=false", "-c", "gc.auto=0",
        "fetch", "--no-tags", "--no-prune", "--no-recurse-submodules", "--no-auto-gc",
        "--refmap=", "--no-prune-tags", "--", remote, _mapping(remote),
    ]


def _local_path(path, *, strict=True):
    try:
        path = Path(path)
        # Reject UNC and device namespaces before any filesystem query.
        if not path.is_absolute() or str(path).replace("\\", "/").startswith("//"):
            _refuse()
        if os.name == "nt":
            import ctypes
            if ctypes.windll.kernel32.GetDriveTypeW(str(path.anchor)) not in (2, 3, 6):
                _refuse()
        canonical = path.resolve(strict=strict)
        if str(canonical).replace("\\", "/").startswith("//"):
            _refuse()
        if os.name == "nt" and ctypes.windll.kernel32.GetDriveTypeW(str(canonical.anchor)) not in (2, 3, 6):
            _refuse()
        return canonical
    except (OSError, RuntimeError, ValueError):
        _refuse()


def _is_link(path):
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _environment():
    env = dict(os.environ)
    for name, value in env.items():
        name = name.upper()
        if value and (name in _DANGEROUS_ENV or name.startswith(("GIT_CONFIG_KEY_", "GIT_CONFIG_VALUE_"))
                      or name.startswith("GIT_TRACE") and value.lower() not in ("0", "false")):
            _refuse()
        if name in {"GIT_CONFIG_GLOBAL", "GIT_CONFIG_SYSTEM"} and value:
            if value.casefold() != os.devnull.casefold():
                _local_path(value, strict=False)
    # Pass a private environment through GitRunner; never change process/global settings.
    env.update(GIT_ASKPASS="", SSH_ASKPASS="", GCM_INTERACTIVE="Never",
               GIT_TERMINAL_PROMPT="0", GIT_NO_LAZY_FETCH="1",
               GIT_NO_REPLACE_OBJECTS="1", GIT_TRACE2="0",
               GIT_TRACE2_EVENT="0", GIT_TRACE2_PERF="0")
    return env


def _transport(url, cwd, environment):
    if not url or any(ord(c) < 32 or ord(c) == 127 for c in url):
        _refuse()
    if url.startswith(("//", "\\")):
        _refuse()
    windows_drive = bool(re.match(r"^[A-Za-z]:[\\/]", url))
    try:
        parts = urlsplit(url) if not windows_drive else None
        if parts and parts.scheme.lower() == "https":
            if (not parts.hostname or parts.username is not None or parts.password is not None
                    or parts.query or parts.fragment or any(c.isspace() for c in url)
                    or "\\" in url):
                _refuse()
            _ = parts.port  # validate
            if not parts.path or not re.fullmatch(r"[A-Za-z0-9.:-]+", parts.hostname):
                _refuse()
            for name, value in environment.items():
                upper = name.upper()
                if value and (upper in {"HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "GIT_SSL_NO_VERIFY",
                                        "GIT_SSL_CERT", "GIT_SSL_KEY", "GIT_SSL_CAINFO", "GIT_SSL_CAPATH",
                                        "NETRC", "SSL_CERT_FILE", "SSL_CERT_DIR", "CURL_CA_BUNDLE"}
                              or upper.startswith(("GIT_HTTP_", "GIT_CURL_", "GIT_SSL_"))):
                    _refuse()
            # libcurl can consult netrc without an interactive Git helper.
            for variable in ("HOME", "USERPROFILE"):
                home = environment.get(variable)
                if home:
                    base = _local_path(home, strict=False)
                    if any(os.path.lexists(base / name) for name in (".netrc", "_netrc")):
                        _refuse()
            return "https", None
        if parts and parts.scheme.lower() == "file":
            if parts.netloc or parts.query or parts.fragment or not parts.path.startswith("/"):
                _refuse()
            if re.search(r"%(?![0-9A-Fa-f]{2})", parts.path):
                _refuse()
            value = unquote(parts.path, errors="strict")
            if os.name == "nt" and re.match(r"^/[A-Za-z]:/", value):
                value = value[1:]
        elif windows_drive or parts and not parts.scheme and not parts.netloc and not parts.query and not parts.fragment:
            value = url
        else:
            _refuse()
        if any(ord(c) < 32 or ord(c) == 127 for c in value) or value.startswith(("//", "\\")):
            _refuse()
        path = Path(value)
        # A drive-relative or scp-like destination is ambiguous.
        if path.drive and not path.is_absolute() or ":" in path.parts[0] and not path.is_absolute():
            _refuse()
        resolved = _local_path(cwd / path)
        if not resolved.is_dir():
            _refuse()
        return "file", resolved
    except (OSError, RuntimeError, ValueError, UnicodeError, IndexError):
        _refuse()


def _digest_parts(*parts):
    digest = hashlib.sha256()
    for part in parts:
        raw = part if isinstance(part, bytes) else str(part).encode("utf-8")
        digest.update(len(raw).to_bytes(8, "big"))
        digest.update(raw)
    return digest.hexdigest()


@dataclass(frozen=True)
class _Plan:
    evidence: AutoFetchEvidence
    environment: dict = field(repr=False, compare=False)


class AutoFetchGuard:
    def __init__(self, runner, path, *, allow_transport=None):
        self.runner, self.path = runner, Path(path)
        self.allow_transport = allow_transport if allow_transport is not None else lambda: True
        self.environment = _environment()
        self.plan = None

    def _raw(self, args, *, cwd=None, limit=_MAX_CONFIG, missing=False):
        result = self.runner.run_bytes(
            ["--no-pager", *args], cwd=self.path if cwd is None else cwd,
            timeout=30, check=False, max_bytes=limit, environment=self.environment,
        )
        if result.returncode == 0:
            return result.stdout
        if missing and result.returncode == 1 and not result.stdout and not result.stderr:
            return b""
        _refuse()

    def _line(self, args, *, cwd=None):
        data = self._raw(args, cwd=cwd)
        if not data.endswith(b"\n"):
            _refuse()
        value = _text(data[:-1].removesuffix(b"\r"))
        if not value:
            _refuse()
        return value

    def _names(self, cwd):
        names = _nul_records(self._raw(
            ["config", "--no-includes", "--null", "--name-only", "--list"], cwd=cwd,
        ))
        if len(names) > 1024:
            _refuse()
        decoded = tuple(_text(n) for n in names)
        # Includes could refer to network or changing external files; reject
        # rather than follow them, before any effective config reader.
        if any(n.lower().startswith(("include.", "includeif.")) for n in decoded):
            _refuse()
        effective = tuple(_text(n) for n in _nul_records(self._raw(
            ["config", "--null", "--name-only", "--list"], cwd=cwd,
        )))
        if effective != decoded:
            _refuse()
        return decoded

    def _options(self, names, protocol, cwd):
        for name in names:
            lower = name.lower()
            if (lower in _UNSAFE_CORE or lower.startswith(("trace2.", "uploadpack.", "remotes."))
                    or lower.startswith("extensions.") and lower not in {
                        "extensions.worktreeconfig", "extensions.objectformat"}):
                _refuse()
            if lower.startswith("remote."):
                match = _REMOTE_KEY.fullmatch(name)
                if (not match or not valid_fetch_remote(match[1]) or match[2] not in _REMOTE_OPTIONS):
                    _refuse()
            if (lower.startswith("fetch.") and lower[6:] not in _FETCH_OPTIONS
                    or lower.startswith("bundle.") or lower.startswith("transfer.bundle")):
                _refuse()
            if lower.startswith("protocol.") and not lower.endswith(".allow"):
                _refuse()
            if protocol == "https":
                # Never read credential records/values; presence of a credential
                # or per-URL HTTP override is enough to refuse.
                if lower.startswith("credential.") or lower.startswith("http.") and lower not in _SAFE_HTTP:
                    _refuse()
        raw = self._raw(["config", "--null", "--get-regexp", _RELEVANT], cwd=cwd, missing=True)
        pairs = _config_pairs(raw)
        for key, value in pairs:
            lower = key.lower()
            if lower.endswith((".mirror", ".skipdefaultupdate", ".skipfetchall")) and value.lower() not in (
                "false", "no", "off", "0",
            ):
                _refuse()
            if lower in {"protocol.allow", f"protocol.{protocol}.allow"} and value.lower() != "always":
                _refuse()
        http_raw, ca_evidence = b"", []
        if protocol == "https":
            http_raw = self._raw(["config", "--null", "--get-regexp", r"^http\..*$"], cwd=cwd, missing=True)
            for key, value in _config_pairs(http_raw):
                lower = key.lower()
                if lower not in _SAFE_HTTP:
                    _refuse()
                if lower in {"http.sslverify", "http.schannelcheckrevoke"} and value.lower() not in (
                    "true", "yes", "on", "1",
                ):
                    _refuse()
                if lower == "http.sslbackend" and value.lower() not in {"openssl", "schannel"}:
                    _refuse()
                if lower == "http.sslcainfo":
                    cert = _local_path(value)
                    if not cert.is_file() or _is_link(cert):
                        _refuse()
                    st = cert.stat()
                    ca_evidence.append((str(cert), st.st_dev, st.st_ino, st.st_size, st.st_mtime_ns))
        return _digest_parts(*names, raw, http_raw, tuple(ca_evidence))

    def _metadata(self, cwd):
        git = _local_path(cwd / self._line(["rev-parse", "--git-dir"], cwd=cwd))
        common = _local_path(cwd / self._line(["rev-parse", "--git-common-dir"], cwd=cwd))
        for base in {git, common}:
            hooks = base / "hooks"
            if _is_link(hooks):
                _refuse()
            if hooks.exists() and (not hooks.is_dir() or any(not child.name.endswith(".sample") for child in hooks.iterdir())):
                _refuse()
        objects = common / "objects"
        for path in (objects, objects / "info", objects / "pack", common / "refs"):
            if _is_link(path):
                _refuse()
        if (any(os.path.lexists(objects / name) for name in ("info/alternates", "info/http-alternates"))
                or any(os.path.lexists(base / "shallow") for base in (git, common))):
            _refuse()
        if any((objects / "pack").glob("*.promisor")):
            _refuse()
        for path in (common / "packed-refs", git / "FETCH_HEAD"):
            if _is_link(path) or (path.exists() and (not path.is_file() or path.stat().st_nlink > 1)):
                _refuse()
        g, c = directory_identity(git), directory_identity(common)
        return git, common, _digest_parts(str(g.path), g.key, str(c.path), c.key)

    @staticmethod
    def _check_ref_logs(common, remote):
        root = common
        for part in ("logs", "refs", "remotes", *remote.split("/")):
            root = root / part
            if _is_link(root):
                _refuse()
            if not root.exists():
                return
            if not root.is_dir():
                _refuse()
        count = 0
        for base, directories, files in os.walk(root, followlinks=False):
            here = Path(base)
            count += len(directories) + len(files)
            if count > 20000:
                _refuse()
            if any(_is_link(here / name) for name in directories):
                _refuse()
            for name in files:
                path = here / name
                if _is_link(path) or not path.is_file() or path.stat().st_nlink > 1:
                    _refuse()

    @staticmethod
    def _check_symbolic(name, target, prefix):
        if target and (name != prefix + "HEAD" or not target.startswith(prefix)
                       or target == name or not valid_ref_part(target[len(prefix):])):
            _refuse()

    def _loose_refs(self, common, remote, prefix):
        # for-each-ref can omit a dangling symbolic ref. Inspect the bounded
        # actual loose namespace as well (packed refs cannot be symbolic).
        root = common
        for part in ("refs", "remotes", *remote.split("/")):
            root = root / part
            if _is_link(root):
                _refuse()
            if not root.exists():
                return
            if not root.is_dir():
                _refuse()
        count = 0
        for base, directories, files in os.walk(root, followlinks=False):
            here = Path(base)
            count += len(directories) + len(files)
            if count > 20000:
                _refuse()
            for name in directories:
                if _is_link(here / name):
                    _refuse()
            for name in files:
                candidate = here / name
                if _is_link(candidate) or not candidate.is_file():
                    _refuse()
                with candidate.open("rb") as stream:
                    value = stream.read(65537)
                if len(value) > 65536:
                    _refuse()
                raw = value.removesuffix(b"\n").removesuffix(b"\r")
                full_name = prefix + candidate.relative_to(root).as_posix()
                if not valid_ref_part(full_name[len(prefix):]):
                    _refuse()
                if raw.startswith(b"ref: "):
                    self._check_symbolic(full_name, _text(raw[5:]), prefix)
                elif not _OID.fullmatch(raw):
                    _refuse()

    def refs(self, remote, *, common=None):
        if not valid_fetch_remote(remote):
            _refuse()
        raw = self._raw(["for-each-ref", _REF_FORMAT, f"refs/remotes/{remote}"], limit=_MAX_REFS)
        prefix = f"refs/remotes/{remote}/"
        if raw and not raw.endswith(b"\n"):
            _refuse()
        for row in raw.split(b"\n")[:-1]:
            fields = row.split(b"\0")
            if len(fields) != 3 or not _OID.fullmatch(fields[1]):
                _refuse()
            name, target = _text(fields[0]), _text(fields[2])
            if not name.startswith(prefix) or not valid_ref_part(name[len(prefix):]):
                _refuse()
            self._check_symbolic(name, target, prefix)
        if common is not None:
            self._loose_refs(common, remote, prefix)
        return _digest_parts(raw)

    def _inspect(self, remote):
        if not valid_fetch_remote(remote):
            _refuse()
        cwd = _local_path(self.path)
        names = self._names(cwd)
        raw_urls = _nul_records(self._raw(
            ["config", "--null", "--get-all", f"remote.{remote}.url"], cwd=cwd, missing=True,
        ))
        if len(raw_urls) != 1 or not raw_urls[0]:
            _refuse()
        # Explicit config provenance before remote get-url (different missing
        # remote exit codes on the supported Git generations).
        original = _text(raw_urls[0])
        effective = self._line(["remote", "get-url", "--all", remote], cwd=cwd)
        protocol, source = _transport(effective, cwd, self.environment)
        inherited = self.environment.get("GIT_ALLOW_PROTOCOL")
        if inherited is not None and protocol not in inherited.split(":"):
            _refuse()
        # Refuse embedded secrets even in the configured pre-rewrite URL.
        if not re.match(r"^[A-Za-z]:[\\/]", original):
            try:
                raw_url = urlsplit(original)
            except ValueError:
                _refuse()
            if raw_url.username is not None or raw_url.password is not None or raw_url.query or raw_url.fragment:
                _refuse()
        config = self._options(names, protocol, cwd)
        rewrites = []
        for key, value in _config_pairs(self._raw(
            ["config", "--null", "--get-regexp", r"^url\..*\.insteadof$"], cwd=cwd, missing=True,
        )):
            if not key.startswith("url.") or not key.endswith(".insteadof"):
                _refuse()
            if original.startswith(value):
                rewrites.append((len(value), key[4:-10] + original[len(value):]))
        if rewrites:
            longest = max(length for length, _ in rewrites)
            if {destination for length, destination in rewrites if length == longest} != {effective}:
                _refuse()
        elif original != effective:
            _refuse()
        mappings = defaultdict(list)
        for key, value in _config_pairs(self._raw(
            ["config", "--null", "--get-regexp", _FETCH_MAP], cwd=cwd, missing=True,
        )):
            match = _REMOTE_KEY.fullmatch(key)
            if not match or match[2] != "fetch" or not valid_fetch_remote(match[1]):
                _refuse()
            mappings[match[1]].append(value)
        if mappings.get(remote) != [_mapping(remote)]:
            _refuse()
        for name, values in mappings.items():
            if values != [_mapping(name)]:
                _refuse()
        # Even a remote with no fetch mapping owns a potentially ambiguous
        # named namespace on case-insensitive filesystems.
        configured_names = {match[1] for key in names if (match := _REMOTE_KEY.fullmatch(key))}
        for name in configured_names:
            left, right = name.casefold(), remote.casefold()
            if name != remote and (left == right or left.startswith(right + "/") or right.startswith(left + "/")):
                _refuse()
        git_dir, common, metadata = self._metadata(cwd)
        self._check_ref_logs(common, remote)
        self.refs(remote, common=common)
        source_evidence = ""
        if source is not None:
            source_config = self._options(self._names(source), "file", source)
            bare = self._line(["rev-parse", "--is-bare-repository"], cwd=source)
            if bare not in ("true", "false"):
                _refuse()
            if bare == "false" and _local_path(self._line(["rev-parse", "--show-toplevel"], cwd=source)) != source:
                _refuse()
            _, _, source_metadata = self._metadata(source)
            identity = directory_identity(source)
            source_evidence = _digest_parts(str(identity.path), identity.key, source_config, source_metadata)
        # Worktree identity itself matters even if a replaced directory points
        # back to the same git/common directory. The old consent cannot migrate.
        work = directory_identity(cwd)
        evidence = AutoFetchEvidence(
            remote=remote, transport=protocol,
            fingerprint=_digest_parts("auto-fetch-v1", original, effective, config, work.key,
                                      metadata, source_evidence),
        )
        self.operation_paths = (git_dir, common)
        env = dict(self.environment)
        env.update(GIT_ALLOW_PROTOCOL=protocol, GIT_PROTOCOL_FROM_USER="0")
        return _Plan(evidence=evidence, environment=env)

    def inspect(self, remote):
        try:
            self.plan = self._inspect(remote)
        except (GitAutoFetchUnavailable, GitTimeoutError):
            raise
        except (GitError, OSError, ValueError, RuntimeError, UnicodeError):
            _refuse()
        return self.plan.evidence

    def fetch(self, remote, *, timeout):
        previous = self.plan
        if previous is None or previous.evidence.remote != remote:
            _refuse()
        # Same instance was preflighted under the write reservation. Recheck
        # directly before transport, including actual loose destination refs.
        # A new environment is checked as well, not inherited from old consent.
        self.environment = _environment()
        if self.inspect(remote) != previous.evidence:
            _refuse()
        args = tracking_fetch_arguments(remote)
        if self.plan.evidence.transport == "https":
            # Never follow a redirect to an unconfirmed endpoint or use a
            # credential/askpass helper. These are per invocation only.
            args = ["-c", "http.followRedirects=false", "-c", "credential.helper=",
                    "-c", "core.askPass=", *args]
        markers = ("MERGE_HEAD", "CHERRY_PICK_HEAD", "REVERT_HEAD", "REBASE_HEAD",
                   "rebase-merge", "rebase-apply", "sequencer")
        from git_visualizer.infrastructure.git.bisect_markers import found_markers
        from git_visualizer.infrastructure.git.replay_receipt import Receipt, bisect_receipts_exist, _check_path
        from git_visualizer.infrastructure.git.repository_location import read_location
        try:
            bisect_dirs = set(self.operation_paths)
            # Bisect checkouts are worktree-local, but automated transport
            # shares the common ref reservation. Do not fetch while another
            # linked worktree's native Bisect is active or ambiguous.
            linked = self.operation_paths[1] / "worktrees"
            try:
                _check_path(linked, directory=True)
            except FileNotFoundError:
                pass
            else:
                for directory in linked.iterdir():
                    _check_path(directory, directory=True)
                    bisect_dirs.add(directory)
            bisect = any(found_markers(base) for base in bisect_dirs)
            if bisect_receipts_exist():
                bisect |= Receipt(read_location(self.runner, self.path), purpose="bisect").read() is not None
        except (GitError, OSError, ValueError):
            raise GitAutoFetchDeferred("Automatic Fetch deferred: uncertain Bisect state")
        if (not self.allow_transport() or bisect
                or any(os.path.lexists(base / name) for base in self.operation_paths for name in markers)):
            raise GitAutoFetchDeferred("Automatic Fetch deferred before transport")
        self.runner.run_bytes(args, cwd=self.path, timeout=timeout, max_bytes=_MAX_CONFIG,
                              read_only=False, environment=self.plan.environment)
