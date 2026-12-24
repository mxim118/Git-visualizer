"""Real isolated local tracking-only Fetch and guarded refusals."""
from pathlib import Path
import subprocess

import pytest

from git_visualizer.application.services.remote_service import RemoteService
from git_visualizer.application.services.repository_service import RepositoryService
from git_visualizer.domain.models.auto_fetch import AutoFetchConsent, AutoFetchOutcome
from git_visualizer.infrastructure.git.git_errors import GitAutoFetchUnavailable
from git_visualizer.infrastructure.git.git_repository import GitRepository
from git_visualizer.infrastructure.git.git_runner import GitRunner
from git_visualizer.infrastructure.git.auto_fetch import tracking_fetch_arguments


class RecordingRunner(GitRunner):
    def __init__(self):
        super().__init__()
        self.calls = []

    def run(self, args, **kw):
        self.calls.append((tuple(args), kw.get("_environment")))
        return super().run(args, **kw)

    @property
    def fetches(self):
        return [(args, env) for args, env in self.calls if "fetch" in args]


@pytest.fixture
def bare_pair(tmp_path, make_repo, git, monkeypatch):
    monkeypatch.setenv("GIT_ALLOW_PROTOCOL", "file")
    source = make_repo("seed")
    bare = tmp_path / "remote repository.git"
    bare.mkdir()
    git(bare, "init", "--bare", "-q")
    git(source, "remote", "add", "origin", str(bare))
    git(source, "push", "-q", "origin", "main")
    git(source, "branch", "obsolete")
    git(source, "push", "-q", "origin", "obsolete")
    git(bare, "symbolic-ref", "HEAD", "refs/heads/main")
    a, b = tmp_path/"clone A", tmp_path/"clone Б"
    git(tmp_path, "clone", "-q", str(bare), str(a))
    git(tmp_path, "clone", "-q", str(bare), str(b))
    return a, b, bare


def services(path):
    runner = RecordingRunner()
    factory = lambda p: GitRepository(runner, p)
    opened = RepositoryService(factory).open_context(path)
    return runner, RemoteService(factory), opened


def consent(service, opened, remote="origin"):
    evidence = service.inspect_auto_fetch(opened.repository, opened.location, remote)
    return AutoFetchConsent(location=opened.location, remote=remote, fingerprint=evidence.fingerprint, interval=5)


def commit(git, path, text):
    (path/"file0.txt").write_text(text, encoding="utf-8")
    git(path,"add","--","file0.txt")
    git(path,"-c","user.name=Test","-c","user.email=test@example.com","-c","commit.gpgsign=false",
        "commit","-qm",text)
    return git(path,"rev-parse","HEAD").strip()


def protect(git, path):
    return (
        git(path,"symbolic-ref","HEAD"),
        git(path,"rev-parse","HEAD"),
        git(path,"for-each-ref","--format=%(refname)%00%(objectname)","refs/heads","refs/tags"),
        (path/".git/index").read_bytes(),
        (path/".git/config").read_bytes(),
        (path/"file0.txt").read_bytes(),
    )


def test_tracking_only_fetch_preserves_protected_state_and_refuses_stale_lease(bare_pair, git):
    a,b,bare = bare_pair
    runner, service, opened = services(a)
    old = consent(service, opened)
    lease = service.prepare_lease(opened.repository, "refs/heads/main")
    assert lease.expected_oid == git(a,"rev-parse","refs/remotes/origin/main").strip()
    obsolete = git(a,"rev-parse","refs/remotes/origin/obsolete").strip()
    oid = commit(git,b,"competing commit")
    git(b,"tag","new-tag")
    git(b,"push","-q","origin","main","refs/tags/new-tag")
    git(b,"push","-q","origin","--delete","obsolete")
    (a/"file0.txt").write_text("dirty draft",encoding="utf-8")
    git(a,"add","--","file0.txt")
    (a/"file0.txt").write_text("unstaged draft",encoding="utf-8")
    before = protect(git,a)
    result = service.auto_fetch(opened.repository,old)
    assert result.outcome is AutoFetchOutcome.SUCCESS and result.attempted and result.refs_changed
    assert protect(git,a) == before
    assert git(a,"rev-parse","refs/remotes/origin/main").strip() == oid
    assert git(a,"rev-parse","refs/remotes/origin/obsolete").strip() == obsolete
    assert git(a,"tag","--list","new-tag").strip() == ""
    assert len(runner.fetches) == 1
    argv,env = runner.fetches[0]
    assert list(argv) == tracking_fetch_arguments("origin")
    assert env["GIT_ALLOW_PROTOCOL"] == "file"
    assert env["GIT_ASKPASS"] == env["SSH_ASKPASS"] == "" and env["GIT_TERMINAL_PROMPT"] == "0"
    with pytest.raises(ValueError,match="tracking ref"):
        service.send_lease(opened.repository,lease,typed_branch=lease.branch)
    assert not any("push" in args for args,_ in runner.calls)
    assert git(bare,"rev-parse","refs/heads/main").strip() == oid


@pytest.mark.parametrize("kind", [
    "additional", "mirror", "overlap", "case-overlap", "multiple-url", "ssh",
    "uploadpack", "hook", "dangling-symref", "source-hook-config",
    "promisor", "rewrite-conflict", "disabled-remote",
])
def test_config_or_symbolic_destination_refused_before_transport(bare_pair, git, kind):
    a,b,bare = bare_pair
    runner,service,opened = services(a)
    old = consent(service,opened)
    if kind == "additional":
        git(a,"config","--add","remote.origin.fetch","+refs/heads/main:refs/heads/unexpected")
    elif kind == "mirror":
        git(a,"config","remote.origin.mirror","true")
    elif kind == "overlap":
        git(a,"config","remote.origin/nested.url",str(bare))
        git(a,"config","remote.origin/nested.fetch","+refs/heads/*:refs/remotes/origin/nested/*")
    elif kind == "case-overlap":
        git(a,"config","remote.Origin.fetch","+refs/heads/*:refs/remotes/Origin/*")
    elif kind == "multiple-url":
        git(a,"config","--add","remote.origin.url",str(bare))
    elif kind == "ssh":
        git(a,"remote","set-url","origin","ssh://example.invalid/repo")
    elif kind == "uploadpack":
        git(a,"config","remote.origin.uploadpack","synthetic-untrusted-command")
    elif kind == "hook":
        (a/".git/hooks/reference-transaction").write_text("synthetic: must not run")
    elif kind == "dangling-symref":
        git(a,"symbolic-ref","refs/remotes/origin/escape","refs/heads/nonexistent")
    elif kind == "source-hook-config":
        git(bare,"config","uploadpack.packObjectsHook","synthetic-untrusted-command")
    elif kind == "promisor":
        git(a,"config","remote.origin.promisor","true")
    elif kind == "rewrite-conflict":
        git(a,"config","remote.origin.url","short:repo")
        git(a,"config",f"url.{bare}.insteadOf","short:repo")
        git(a,"config",f"url.{b}.insteadOf","short:repo")
    elif kind == "disabled-remote":
        git(a,"config","remote.origin.skipDefaultUpdate","true")
    with pytest.raises(GitAutoFetchUnavailable):
        service.inspect_auto_fetch(opened.repository,opened.location,"origin")
    result = service.auto_fetch(opened.repository,old)
    assert result.outcome is AutoFetchOutcome.RECONFIRM and not result.attempted
    assert not runner.fetches
    assert git(a,"branch","--list","unexpected").strip() == ""


def test_rewritten_local_destination_fingerprint_and_changed_config(bare_pair,git,tmp_path):
    a,b,bare=bare_pair
    runner,service,opened=services(a)
    git(a,"remote","set-url","origin","testalias:repo")
    git(a,"config",f"url.{bare}.insteadOf","testalias:repo")
    first = consent(service,opened)
    assert first.fingerprint == consent(service,opened).fingerprint
    assert service.auto_fetch(opened.repository,first).outcome is AutoFetchOutcome.SUCCESS
    git(a,"config","fetch.prune","true")
    assert service.auto_fetch(opened.repository,first).outcome is AutoFetchOutcome.RECONFIRM
    assert len(runner.fetches) == 1
    second = consent(service,opened)
    assert second.fingerprint != first.fingerprint
    # Another valid, local destination is still a new consent.
    other=tmp_path/"other bare.git"
    other.mkdir()
    git(other,"init","--bare","-q")
    git(a,"config","--unset-all",f"url.{bare}.insteadOf")
    git(a,"config",f"url.{other}.insteadOf","testalias:repo")
    assert service.auto_fetch(opened.repository,second).outcome is AutoFetchOutcome.RECONFIRM
    assert len(runner.fetches) == 1


def test_no_remote_or_external_operation_never_fetches(bare_pair,git):
    a,b,bare=bare_pair
    runner,service,opened=services(a)
    old=consent(service,opened)
    head=git(a,"rev-parse","HEAD").strip()
    (a/".git/MERGE_HEAD").write_text(head+"\n",encoding="ascii")
    assert service.auto_fetch(opened.repository,old).outcome is AutoFetchOutcome.DEFERRED
    (a/".git/MERGE_HEAD").unlink()
    git(a,"remote","remove","origin")
    with pytest.raises(GitAutoFetchUnavailable):
        service.inspect_auto_fetch(opened.repository,opened.location,"origin")
    assert service.auto_fetch(opened.repository,old).outcome is AutoFetchOutcome.RECONFIRM
    assert not runner.fetches


def test_timeout_may_change_refs_rereads_once_and_does_not_retry(bare_pair,git,monkeypatch):
    a,b,bare=bare_pair
    runner,service,opened=services(a)
    old=consent(service,opened)
    # Emulate an interrupted fetch that changed one ref in this disposable
    # clone before timeout; no synthetic process contacts a remote.
    local_oid=commit(git,a,"local alternate oid")
    process=runner._process_runner
    attempts=[]
    def timed(command, **kwargs):
        if "fetch" in command:
            attempts.append(command)
            assert kwargs["timeout"] <= 120
            git(a,"update-ref","refs/remotes/origin/main",local_oid)
            raise subprocess.TimeoutExpired(command,kwargs["timeout"])
        return process(command,**kwargs)
    monkeypatch.setattr(runner,"_process_runner",timed)
    result=service.auto_fetch(opened.repository,old)
    assert result.outcome is AutoFetchOutcome.TIMEOUT and result.attempted and result.refs_changed is True
    assert len(attempts)==1
    fetch_index=next(i for i,(args,_) in enumerate(runner.calls) if "fetch" in args)
    assert any("for-each-ref" in args for args,_ in runner.calls[fetch_index+1:])


def test_loopback_https_noninteractive_fetch_auth_and_redirect_refusal(bare_pair, git, tmp_path, monkeypatch):
    """Only TLS on 127.0.0.1 serving the same disposable local bare."""
    import functools
    from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
    import os
    import shutil
    import ssl
    import threading
    from urllib.parse import quote

    a,b,bare = bare_pair
    oid = commit(git,b,"loopback TLS commit")
    git(b,"push","-q","origin","main")
    git(bare,"update-server-info")
    # OpenSSL is an optional test tool (not an application dependency).
    options = [
        shutil.which("openssl"),
        str(Path(os.environ.get("ProgramFiles", "C:/Program Files"))/"Git/ucrt64/bin/openssl.exe"),
        str(Path(os.environ.get("ProgramFiles", "C:/Program Files"))/"Git/usr/bin/openssl.exe"),
    ]
    exe = next((p for p in options if p and Path(p).is_file()),None)
    if not exe:
        pytest.skip("OpenSSL unavailable for disposable loopback certificate")
    cfg = tmp_path/"openssl.cnf"
    cfg.write_text("[req]\nprompt=no\ndistinguished_name=dn\nx509_extensions=v3\n"
                   "[dn]\nCN=localhost\n[v3]\nsubjectAltName=DNS:localhost,IP:127.0.0.1\n"
                   "basicConstraints=critical,CA:TRUE\nkeyUsage=critical,keyCertSign,digitalSignature,keyEncipherment\n",
                   encoding="ascii")
    cert,key=tmp_path/"loopback-cert.pem",tmp_path/"loopback-key.pem"
    subprocess.run([exe,"req","-x509","-newkey","rsa:2048","-nodes","-days","2",
                    "-config",str(cfg),"-keyout",str(key),"-out",str(cert)],
                   cwd=tmp_path,check=True,stdout=subprocess.DEVNULL,stderr=subprocess.DEVNULL,timeout=30)
    requests=[]
    class Handler(SimpleHTTPRequestHandler):
        def log_message(self,*_):
            pass
        def do_GET(self):
            requests.append((self.path, bool(self.headers.get("Authorization"))))
            if self.path.startswith("/private/"):
                self.send_response(401)
                self.send_header("WWW-Authenticate",'Basic realm="isolated-test"')
                self.end_headers()
                return
            if self.path.startswith("/redirect/"):
                self.send_response(302)
                self.send_header("Location","/do-not-follow/")
                self.end_headers()
                return
            super().do_GET()
    server = ThreadingHTTPServer(("127.0.0.1",0), functools.partial(Handler,directory=str(tmp_path)))
    context=ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(cert,key)
    server.socket=context.wrap_socket(server.socket,server_side=True)
    thread=threading.Thread(target=server.serve_forever,daemon=True)
    thread.start()
    try:
        # The test process and children are restricted to our loopback URL;
        # remove proxy and external TLS overrides only from this fixture.
        for name in tuple(os.environ):
            if name.upper() in {"HTTP_PROXY","HTTPS_PROXY","ALL_PROXY","GIT_SSL_NO_VERIFY",
                                "SSL_CERT_FILE","SSL_CERT_DIR","CURL_CA_BUNDLE","NETRC"} or name.upper().startswith(
                                    ("GIT_HTTP_","GIT_CURL_","GIT_SSL_")):
                monkeypatch.delenv(name,raising=False)
        monkeypatch.setenv("GIT_ALLOW_PROTOCOL","https")
        git(a,"config","http.sslBackend","openssl")
        git(a,"config","http.sslCAInfo",str(cert))
        base=f"https://127.0.0.1:{server.server_port}"
        git(a,"remote","set-url","origin",base+"/"+quote(bare.name))
        runner,service,opened=services(a)
        first=consent(service,opened)
        assert not requests
        result=service.auto_fetch(opened.repository,first)
        assert result.outcome is AutoFetchOutcome.SUCCESS and result.refs_changed
        assert git(a,"rev-parse","refs/remotes/origin/main").strip()==oid
        assert requests and not any(auth for _,auth in requests)
        count=len(requests)
        git(a,"config","credential.helper","synthetic-helper-must-not-run")
        with pytest.raises(GitAutoFetchUnavailable):
            service.inspect_auto_fetch(opened.repository,opened.location,"origin")
        assert service.auto_fetch(opened.repository,first).outcome is AutoFetchOutcome.RECONFIRM
        assert len(requests)==count
        git(a,"config","--unset-all","credential.helper")
        git(a,"remote","set-url","origin",base+"/private/repo.git")
        private=consent(service,opened)
        result=service.auto_fetch(opened.repository,private)
        assert result.outcome is AutoFetchOutcome.AUTH and result.attempted
        assert any(path.startswith("/private/") for path,_ in requests)
        assert not any(auth for _,auth in requests)
        git(a,"remote","set-url","origin",base+"/redirect/repo.git")
        redirect=consent(service,opened)
        result=service.auto_fetch(opened.repository,redirect)
        assert result.outcome is not AutoFetchOutcome.SUCCESS and result.attempted
        assert any(path.startswith("/redirect/") for path,_ in requests)
        assert not any(path.startswith("/do-not-follow/") for path,_ in requests)
        assert len(runner.fetches)==3
        assert all(env["GIT_ALLOW_PROTOCOL"]=="https" and env["GIT_ASKPASS"]==env["SSH_ASKPASS"]==""
                   for _,env in runner.fetches)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_worktree_replacement_and_local_endpoint_replacement_do_not_inherit_consent(bare_pair,git,tmp_path):
    a,b,bare=bare_pair
    runner,service,opened=services(a)
    old=consent(service,opened)
    # First replace the actual bare endpoint at the same configured URL.
    bare.rename(tmp_path/"former bare")
    bare.mkdir()
    git(bare,"init","--bare","-q")
    other=consent(service,opened)
    assert other.fingerprint!=old.fingerprint
    assert service.auto_fetch(opened.repository,old).outcome is AutoFetchOutcome.RECONFIRM
    # Replace the worktree directory itself. A clone at that same path is a
    # new physical object even though its remote is byte-for-byte identical.
    a.rename(tmp_path/"former clone")
    git(tmp_path,"clone","-q",str(bare),str(a))
    assert service.auto_fetch(opened.repository,other).outcome is AutoFetchOutcome.RECONFIRM
    assert not runner.fetches


def test_file_uri_with_spaces_and_permission_revocation_before_transport(bare_pair,git):
    a,b,bare=bare_pair
    runner,service,opened=services(a)
    git(a,"remote","set-url","origin",bare.as_uri())
    old=consent(service,opened)
    oid=commit(git,b,"file URL commit")
    git(b,"push","-q","origin","main")
    # The permit is checked both before preflight and after its final
    # inspection, before starting the process.
    checks=[]
    def allow():
        checks.append(True)
        return len(checks)<3
    result=service.auto_fetch(opened.repository,old,allow_transport=allow)
    assert result.outcome is AutoFetchOutcome.DEFERRED and not result.attempted
    assert len(checks)>=3 and not runner.fetches
    result=service.auto_fetch(opened.repository,old)
    assert result.outcome is AutoFetchOutcome.SUCCESS
    assert git(a,"rev-parse","refs/remotes/origin/main").strip()==oid
