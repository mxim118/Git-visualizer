"""Narrow CPython Windows suspended-process adapter (decision 134).

No subprocess monkey patch or general shell API: only exact application name,
Unicode argv/env, three explicit inheritable standard handles, primary thread.
"""
import math
import msvcrt
import os
import subprocess
import sys
import threading
from contextlib import contextmanager

try:
    import _winapi
except ImportError:  # capability failure must be determined before any launch
    _winapi = None

from git_visualizer.infrastructure.git._windows_process_tree import (
    CREATE_SUSPENDED, resume_primary_thread, resume_suspended_process,
)

# All launches from this adapter coordinate construction/closing of their
# temporary inheritable duplicates. Each CreateProcess has its own HANDLE_LIST.
_launch_lock = threading.Lock()
_REQUIRED = ("CreateProcess", "DuplicateHandle", "GetCurrentProcess", "CloseHandle",
             "WaitForSingleObject", "GetExitCodeProcess", "TerminateProcess",
             "DUPLICATE_SAME_ACCESS", "WAIT_TIMEOUT", "WAIT_OBJECT_0", "INFINITE")


def primary_available() -> bool:
    return (_winapi is not None
            and all(hasattr(_winapi, name) for name in _REQUIRED)
            and hasattr(subprocess.STARTUPINFO(), "lpAttributeList"))


def resolve_executable(executable: str) -> str:
    """Resolve once using the parent's executable search, not child cwd/env.

    A caller-specified path remains relative to the parent if explicitly
    relative. Bare executable names search the application/system and absolute
    parent PATH directories, never an implicit working directory or a shell.
    Extensionless names resolve only to .exe; batch scripts are not Git CLI.
    """
    if not executable or "\0" in executable:
        raise FileNotFoundError("Git executable is missing")
    stem, suffix = os.path.splitext(executable)
    if suffix and suffix.lower() != ".exe":
        raise FileNotFoundError("Git executable must be a Windows executable")
    name = executable if suffix else executable + ".exe"
    drive, _ = os.path.splitdrive(name)
    if drive or os.path.dirname(name):
        candidate = os.path.abspath(name)
        if os.path.isfile(candidate):
            return candidate
        raise FileNotFoundError("Git executable not found")
    system_root = os.environ.get("SystemRoot", r"C:\Windows")
    parents = [os.path.dirname(sys.executable), os.path.join(system_root, "System32"),
               os.path.join(system_root, "System"), system_root]
    parents.extend(os.environ.get("PATH", "").split(os.pathsep))
    for directory in parents:
        directory = directory.strip('"')
        if not os.path.isabs(directory):
            continue
        candidate = os.path.join(directory, name)
        if os.path.isfile(candidate):
            return os.path.abspath(candidate)
    raise FileNotFoundError("Git executable not found")


@contextmanager
def _stdio_handles(stdin, stdout, stderr):
    own = []
    with _launch_lock:
        try:
            process = _winapi.GetCurrentProcess()
            for stream in (stdin, stdout, stderr):
                own.append(_winapi.DuplicateHandle(
                    process, msvcrt.get_osfhandle(stream.fileno()), process,
                    0, True, _winapi.DUPLICATE_SAME_ACCESS,
                ))
            yield own
        finally:
            error = None
            for handle in reversed(own):
                try:
                    _winapi.CloseHandle(handle)
                except OSError as exc:
                    error = error or exc
            if error is not None:
                raise error


class PrimaryProcess:
    """Owns the initial hProcess/hThread until explicit close."""

    def __init__(self, executable, command, *, stdin, stdout, stderr, cwd, env, flags):
        self.handle = self.thread = None
        self.returncode = None
        try:
            with _stdio_handles(stdin, stdout, stderr) as handles:
                startup = subprocess.STARTUPINFO(
                    dwFlags=subprocess.STARTF_USESTDHANDLES,
                    hStdInput=handles[0], hStdOutput=handles[1], hStdError=handles[2],
                    lpAttributeList={"handle_list": handles},
                )
                self.handle, self.thread, self.pid, _ = _winapi.CreateProcess(
                    executable, subprocess.list2cmdline(command), None, None, True,
                    flags | CREATE_SUSPENDED, env, cwd, startup,
                )
        except BaseException:
            # Even a stdio-cleanup failure following CreateProcess must not
            # abandon the suspended process or the primary thread.
            if self.handle is not None:
                try:
                    self.kill()
                    self.wait(5)
                finally:
                    self.close()
            raise

    def resume(self):
        resume_primary_thread(self.thread)
        _winapi.CloseHandle(self.thread)
        self.thread = None

    def poll(self):
        if self.returncode is not None:
            return self.returncode
        result = _winapi.WaitForSingleObject(self.handle, 0)
        if result == _winapi.WAIT_TIMEOUT:
            return None
        if result != _winapi.WAIT_OBJECT_0:
            raise OSError("Cannot query the owned Git process")
        self.returncode = _winapi.GetExitCodeProcess(self.handle)
        return self.returncode

    def wait(self, timeout=None):
        if self.returncode is not None:
            return self.returncode
        millis = (_winapi.INFINITE if timeout is None
                  else min(_winapi.INFINITE - 1, max(0, math.ceil(timeout * 1000))))
        result = _winapi.WaitForSingleObject(self.handle, millis)
        if result == _winapi.WAIT_TIMEOUT:
            raise subprocess.TimeoutExpired("Git process", timeout)
        if result != _winapi.WAIT_OBJECT_0:
            raise OSError("Cannot wait for the owned Git process")
        self.returncode = _winapi.GetExitCodeProcess(self.handle)
        return self.returncode

    def kill(self):
        if self.poll() is None:
            try:
                _winapi.TerminateProcess(self.handle, 1)
            except PermissionError:
                if self.poll() is None:
                    raise

    def close(self):
        error = None
        for attribute in ("thread", "handle"):
            handle = getattr(self, attribute)
            if handle is not None:
                try:
                    _winapi.CloseHandle(handle)
                    setattr(self, attribute, None)
                except OSError as exc:
                    error = error or exc
        if error is not None:
            raise error


class LegacySuspendedProcess:
    """Pre-launch capability fallback only; still owns a suspended process."""

    def __init__(self, executable, command, *, stdin, stdout, stderr, cwd, env, flags):
        with _launch_lock:
            self._process = subprocess.Popen(
                command, executable=executable, stdin=stdin, stdout=stdout, stderr=stderr,
                cwd=cwd, env=env, shell=False, close_fds=True,
                creationflags=flags | CREATE_SUSPENDED,
            )
        try:
            self.handle = self._process._handle
            self.pid = self._process.pid
        except BaseException:
            self._process.kill()
            self._process.wait(timeout=5)
            raise

    @property
    def returncode(self):
        return self._process.returncode

    def resume(self):
        resume_suspended_process(self.pid)

    def poll(self):
        return self._process.poll()

    def wait(self, timeout=None):
        return self._process.wait(timeout=timeout)

    def kill(self):
        self._process.kill()

    def close(self):
        self._process._handle.Close()


def create_suspended(command, *, stdin, stdout, stderr, cwd, env, flags):
    executable = resolve_executable(command[0])
    # Never catch an error from CreateProcess and try a second time: fallback
    # is a feature decision made before the first child is created.
    process_type = PrimaryProcess if primary_available() else LegacySuspendedProcess
    return process_type(executable, command, stdin=stdin, stdout=stdout, stderr=stderr,
                        cwd=cwd, env=env, flags=flags)
