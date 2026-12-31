"""Resolve only unambiguous upstreams and validate Git's exact porcelain record."""
from git_visualizer.localization import tr

import hashlib

from git_visualizer.domain.models.lease import LeasePreview, LeasePushOutcome, valid_ref_part, validate_lease
from git_visualizer.domain.models.commit import is_full_commit_hash
from .git_errors import GitCommandError, GitOutputParseError


def unavailable():
    return ValueError(tr('Нужен однозначный upstream именованного remote с одной целью отправки. Проверьте настройки и при необходимости выполните Fetch вручную.'))


def push_arguments(remote, branch, source_oid, expected_oid):
    validate_lease(remote, branch, source_oid, expected_oid)
    target = "refs/heads/" + branch
    return ["-c", "push.followTags=false", "push", "--porcelain", "--recurse-submodules=no",
            f"--force-with-lease={target}:{expected_oid}", remote, f"{source_oid}:{target}"]


def parse_outcome(output, source_oid, target, command=()):
    lines = output.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    lines = [line.removesuffix("\r") for line in lines]
    if lines and lines[0].startswith("To ") and "\t" not in lines[0]:
        lines.pop(0)
    if lines and lines[-1] == "Done":
        lines.pop()
    if len(lines) == 1:
        fields = lines[0].split("\t")
        if len(fields) == 3 and fields[1] == f"{source_oid}:refs/heads/{target}" and fields[2]:
            if fields[0] in ("+", " "):
                return LeasePushOutcome.UPDATED
            if fields[0] == "=":
                return LeasePushOutcome.UP_TO_DATE
    raise GitOutputParseError(tr('Не удалось подтвердить результат отправки.'), command=command)


def _values(run, args, timeout):
    result = run(["config", "--null", *args], check=False, timeout=timeout)
    if result.returncode == 1 and not result.stdout:
        return ()
    if result.returncode:
        # Keep raw config values and URLs out of error details.
        raise GitCommandError(result.returncode, command=result.command, stdout="", stderr="config read failed")
    fields = result.stdout.split("\0")
    if fields.pop() != "" or any("\ufffd" in item for item in fields):
        raise unavailable()
    return tuple(fields)


def _match(pattern, value):
    if "*" not in pattern:
        return "" if pattern == value else None
    if pattern.count("*") != 1:
        raise unavailable()
    prefix, suffix = pattern.split("*")
    if value.startswith(prefix) and value.endswith(suffix) and len(value)>=len(prefix)+len(suffix):
        return value[len(prefix):len(value)-len(suffix) if suffix else None]
    return None


def _check_mapping(rows, remote, source, tracking):
    matches = 0
    for row in rows:
        key, sep, spec = row.partition("\n")
        if not sep or not key.startswith("remote.") or not key.endswith(".fetch"):
            raise unavailable()
        owner = key[7:-6]
        if spec.startswith("^"):
            if owner == remote and _match(spec[1:], source) is not None:
                raise unavailable()
            continue
        src, colon, dest = spec.removeprefix("+").partition(":")
        if not colon:  # fetch into FETCH_HEAD only, no tracking destination
            continue
        if not src or not dest or src.count("*") != dest.count("*") or src.count("*")>1:
            raise unavailable()
        from_target, to_tracking = _match(src, source), _match(dest, tracking)
        if to_tracking is not None:
            if owner != remote or src.replace("*",to_tracking) != source:
                raise unavailable()
            matches += 1
        if owner == remote and from_target is not None and dest.replace("*",from_target) != tracking:
            raise unavailable()
    if matches != 1:
        raise unavailable()


def read_lease(run,current,source_oid,timeout):
    if not valid_ref_part(current) or not is_full_commit_hash(source_oid):
        raise unavailable()
    def values(key):
        return _values(run, ["--get-all",key],timeout)
    def one(items):
        if len(items)!=1 or not items[0]:
            raise unavailable()
        return items[0]
    remote = one(values(f"branch.{current}.remote"))
    target = one(values(f"branch.{current}.merge"))
    if not valid_ref_part(remote) or not target.startswith("refs/heads/"):
        raise unavailable()
    branch = target.removeprefix("refs/heads/")
    if not valid_ref_part(branch):
        raise unavailable()
    tracking = f"refs/remotes/{remote}/{branch}"
    source = "refs/heads/" + current
    fmt = ("--format=%(refname)%00%(upstream)%00%(upstream:remotename)%00%(upstream:remoteref)"
           "%00%(objectname)%00%(objecttype)%00%(symref)")
    facts = run(["for-each-ref",fmt,source],timeout=timeout).stdout.removesuffix("\n").split("\0")
    if facts != [source,tracking,remote,target,source_oid,"commit",""]:
        raise unavailable()
    specs = _values(run,["--get-regexp",r"^remote\..*\.fetch$"],timeout)
    _check_mapping(specs,remote,target,tracking)
    mirrors = _values(run,["--bool","--get-all",f"remote.{remote}.mirror"],timeout)
    if mirrors not in ((),("false",)):
        raise unavailable()
    urls,pushurls = values(f"remote.{remote}.url"),values(f"remote.{remote}.pushurl")
    # Reject multi-valued destinations rather than relying on a first URL.
    one(urls)
    if pushurls:
        one(pushurls)
    effective = []
    for mode in ([],["--push"]):
        # Multiplicity is checked above using config --get-all; resolve this one URL only.
        result = run(["remote","get-url",*mode,remote],timeout=timeout)
        url = one(result.stdout.removesuffix("\n").split("\n"))
        if any(ord(c)<32 or ord(c)==127 or c=="\ufffd" for c in url):
            raise unavailable()
        effective.append(url)
    tracking_result = run(["show-ref","--verify","--hash",tracking],check=False,timeout=timeout)
    expected = tracking_result.stdout.removesuffix("\n")
    if tracking_result.returncode or not is_full_commit_hash(expected):
        raise unavailable()
    # Do not mistake a symbolic tracking alias, a missing object or a non-commit
    # for direct evidence about the destination branch.
    direct = run(["for-each-ref","--format=%(refname)%00%(objectname)%00%(objecttype)%00%(symref)",tracking],
                 timeout=timeout).stdout.removesuffix("\n").split("\0")
    if direct != [tracking,expected,"commit",""]:
        raise unavailable()
    # Do not keep actual credentials/URLs as part of the confirmation token.
    # Fingerprint includes effective insteadOf/pushInsteadOf outcome.
    push_remote = values(f"branch.{current}.pushRemote")
    default_remote = values("remote.pushDefault")
    push_specs = values(f"remote.{remote}.push")
    if (push_remote or default_remote) not in ((), (remote,)) or len(push_specs) > 1:
        raise unavailable()
    evidence = (remote,target,specs,mirrors,urls,pushurls,tuple(effective),
                push_remote,default_remote,push_specs)
    return LeasePreview(current=current,remote=remote,branch=branch,source_oid=source_oid,expected_oid=expected,
                        config_id=hashlib.sha256(repr(evidence).encode("utf-8")).hexdigest())
