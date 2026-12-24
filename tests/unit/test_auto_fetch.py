"""Deterministic scheduling/consent and raw preflight protocol tests."""
from dataclasses import replace
from pathlib import Path

import pytest

from git_visualizer.domain.models.auto_fetch import (
    AutoFetchConsent, AutoFetchOutcome, DEFAULT_FETCH_INTERVAL,
    FETCH_INTERVALS,
)
from git_visualizer.domain.models.repository_location import DirectoryIdentity, RepositoryLocation
from git_visualizer.infrastructure.git.auto_fetch import (
    _config_pairs, _transport, tracking_fetch_arguments, _environment,
)
from git_visualizer.infrastructure.git.git_errors import GitAutoFetchUnavailable
from git_visualizer.presentation.workers.auto_fetch import FetchSchedule


def location(path, identity=1):
    return RepositoryLocation(
        worktree=DirectoryIdentity(path=path, device=1, file_id=identity),
        git_dir=DirectoryIdentity(path=path/".git", device=1, file_id=identity+1),
        common_dir=DirectoryIdentity(path=path/".git", device=1, file_id=identity+1),
    )


def test_schedule_full_intervals_no_catchup_and_reset():
    t = [10.]
    schedule = FetchSchedule(lambda: t[0])
    assert schedule.delay() is None
    assert FETCH_INTERVALS == (5, 15, 30, 60) and DEFAULT_FETCH_INTERVAL == 15
    schedule.reset(5)
    assert schedule.delay() == 300
    t[0] += 299
    assert schedule.delay() == 1
    t[0] += 3600
    assert schedule.delay() == 0
    schedule.reset(5)
    assert schedule.delay() == 300
    schedule.reset()
    assert schedule.delay() is None


def test_settings_identity_remote_digest_and_pause_are_bound(app_settings, tmp_path):
    a = location(tmp_path/"A")
    assert app_settings.auto_fetch_consent(str(a.worktree.path)) is None
    consent = AutoFetchConsent(location=a, remote="origin", fingerprint="a"*64, interval=5)
    app_settings.set_auto_fetch_consent(consent)
    app_settings.sync()
    assert app_settings.auto_fetch_consent(str(a.worktree.path)) == consent
    assert not consent.matches(location(a.worktree.path, identity=100))
    assert not consent.matches(location(tmp_path/"B"))
    paused = consent.pause(AutoFetchOutcome.TIMEOUT)
    app_settings.set_auto_fetch_consent(paused)
    assert app_settings.auto_fetch_consent(str(a.worktree.path)) == paused
    data = consent.encode()
    assert "url" not in str(data).lower() and "credential" not in str(data).lower()
    assert AutoFetchConsent.decode({**data, "fingerprint":"bad"}) is None
    assert AutoFetchConsent.decode({**data, "interval":7}) is None
    assert AutoFetchConsent.decode({**data, "remote":"-bad"}) is None
    assert AutoFetchConsent.decode({**data, "paused":"success"}) is None
    app_settings.remove_auto_fetch_consent(str(a.worktree.path))
    assert app_settings.auto_fetch_consent(str(a.worktree.path)) is None


def test_exact_protected_argv_and_nul_config_parser():
    assert tracking_fetch_arguments("origin") == [
        "-c","fetch.writeCommitGraph=false","-c","maintenance.auto=false","-c","gc.auto=0",
        "fetch","--no-tags","--no-prune","--no-recurse-submodules","--no-auto-gc",
        "--refmap=","--no-prune-tags","--","origin","+refs/heads/*:refs/remotes/origin/*",
    ]
    assert _config_pairs(b"remote.origin.fetch\n+refs/heads/*:refs/remotes/origin/*\0") == (
        ("remote.origin.fetch","+refs/heads/*:refs/remotes/origin/*"),
    )
    for malformed in (b"tag\nno-nul", b"key\0", b"key\nline\nline\0", b"\xff\nvalue\0"):
        with pytest.raises(GitAutoFetchUnavailable):
            _config_pairs(malformed)
    for name in ("-bad", "one:two", "one..two", ""):
        with pytest.raises(GitAutoFetchUnavailable):
            tracking_fetch_arguments(name)


@pytest.mark.parametrize("url", [
    "ssh://example.invalid/repo", "git@example.invalid:repo", "http://example.invalid/r",
    "https://name:password@example.invalid/repo", "https://example.invalid/r?token=sentinel",
    "file://unreachable.invalid/share/repo", "//unreachable.invalid/share/repo",
    "ext::dangerous", "https://example.invalid/",
])
def test_unproven_transport_refused_without_network(url, tmp_path):
    if url == "https://example.invalid/":
        # A root HTTPS path is a legitimate repository endpoint; test a proxy
        # environment instead of pretending it is invalid syntax.
        env = {"HTTPS_PROXY":"http://unreachable.invalid"}
    else:
        env = {}
    with pytest.raises(GitAutoFetchUnavailable):
        _transport(url, tmp_path, env)


def test_askpass_scrubbed_and_unsafe_inherited_git_overrides_fail(monkeypatch):
    monkeypatch.setenv("GIT_ASKPASS", "synthetic-should-never-run")
    monkeypatch.setenv("SSH_ASKPASS", "synthetic-should-never-run")
    env = _environment()
    assert env["GIT_ASKPASS"] == env["SSH_ASKPASS"] == ""
    assert env["GIT_TERMINAL_PROMPT"] == "0" and env["GCM_INTERACTIVE"] == "Never"
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    with pytest.raises(GitAutoFetchUnavailable):
        _environment()
