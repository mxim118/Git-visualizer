"""Единственная низкоуровневая точка запуска Git CLI во всём приложении.

GitRunner ничего не знает о репозиториях, истории, ветках и статусе: он только
запускает процесс ``git`` и возвращает результат либо типизированную ошибку.
Рабочий каталог (``cwd``) задаётся при каждом вызове, поэтому один экземпляр
можно использовать для разных репозиториев.

"""

import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from tempfile import TemporaryFile
from contextlib import ExitStack
from types import MappingProxyType
from threading import Lock
from typing import Any

from git_visualizer.infrastructure.git.git_errors import (
    GitCommandError,
    GitLaunchError,
    GitReadLimitError,
    GitNotFoundError,
    GitTimeoutError,
    classify_command_error,
)
from git_visualizer.infrastructure.git.git_logging import log_diagnostic, redact
from git_visualizer.infrastructure.git.safe_operation import UNKNOWN_OPERATION, safe_git_operation
from git_visualizer.domain.models.git_journal import (
    GitCommandJournal, GitCommandOutcome, GitJournalEntry, current_git_context,
)

if sys.platform == "win32":
    from git_visualizer.infrastructure.git._windows_process_tree import (
        WindowsJob,
    )
    from git_visualizer.infrastructure.git._windows_primary_process import create_suspended, resolve_executable

DEFAULT_TIMEOUT_SECONDS = 30.0
_TREE_CLEANUP_TIMEOUT_SECONDS = 5.0

# Переменные окружения, добавляемые каждому процессу Git (ТЗ 9.5, решение 79):
# - LC_ALL=C: сообщения Git на английском независимо от языка системы;
# - GIT_TERMINAL_PROMPT=0: Git не ждёт ввода пароля в консоли, которой у GUI нет;
# - GIT_EDITOR=true: GIT_EDITOR имеет приоритет над core.editor, поэтому
#   унаследованное значение могло бы запустить системный редактор при
#   ``<operation> --continue``. Приложение никогда не показывает интерактивный
#   редактор; ``true`` — штатная команда-заглушка.
GIT_ENV_OVERRIDES: Mapping[str, str] = MappingProxyType(
    {"LC_ALL": "C", "GIT_TERMINAL_PROMPT": "0", "GIT_EDITOR": "true"}
)

# Значение флага Windows CREATE_NO_WINDOW; нужен, чтобы при запуске из оконного
# приложения (без консоли) на каждую команду Git не появлялось чёрное окно.
_WINDOWS_CREATE_NO_WINDOW = 0x08000000

_VERSION_PATTERN = re.compile(r"git version (\d+)\.(\d+)(?:\.(\d+))?")

# Сигнатура совместима с subprocess.run; подменяется в тестах.
ProcessRunner = Callable[..., "subprocess.CompletedProcess[bytes]"]


@dataclass(frozen=True)
class GitResult:
    """Результат завершившегося процесса Git."""

    command: tuple[str, ...]  # полная командная строка, включая исполняемый файл
    returncode: int
    stdout: str
    stderr: str
    raw_stdout: bytes | None = field(default=None, compare=False, repr=False)


@dataclass(frozen=True, kw_only=True)
class GitBytesResult:
    """Raw stdout; never put repository data from stdout in diagnostics."""
    command: tuple[str, ...]
    returncode: int
    stdout: bytes
    stderr: str


@dataclass(frozen=True, order=True)
class GitVersion:
    """Версия Git. Сравнивается по (major, minor, patch); ``raw`` не участвует."""

    major: int
    minor: int
    patch: int = 0
    raw: str = field(default="", compare=False)


class GitRunner:
    """Запускает Git CLI без shell и преобразует сбои запуска в типизированные ошибки."""

    def __init__(
        self,
        git_executable: str = "git",
        default_timeout: float | None = DEFAULT_TIMEOUT_SECONDS,
        *,
        process_runner: ProcessRunner | None = None,
        journal: GitCommandJournal | None = None,
    ) -> None:
        """
        :param git_executable: имя или путь исполняемого файла Git.
        :param default_timeout: timeout по умолчанию в секундах; ``None`` — без ограничения.
        :param process_runner: функция запуска с интерфейсом ``subprocess.run``;
            параметр существует для подмены в тестах.
        """
        self._executable = git_executable
        self._default_timeout = default_timeout
        self._native_process_runner = process_runner is None
        self._process_runner = self._run_process if process_runner is None else process_runner
        self._capability_lock = Lock()
        self._no_lazy_capability = None
        self._journal = journal if journal is not None else GitCommandJournal()

    @property
    def journal(self) -> GitCommandJournal:
        return self._journal

    @property
    def executable(self) -> str:
        return self._executable

    def run_bytes(
        self, args: Sequence[str], *, cwd=None, timeout: float = DEFAULT_TIMEOUT_SECONDS,
        check: bool = True, max_bytes: int, read_only: bool = True,
        stdin_data: bytes | None = None,
        environment: Mapping[str, str] | None = None,
    ) -> GitBytesResult:
        """Bounded raw output through the same process runner and timeout machinery."""
        options = {"stdin_data": stdin_data} if stdin_data is not None else {}
        return self.run(args, cwd=cwd, timeout=timeout, check=check,
                        _byte_limit=max_bytes, _read_only=read_only, _require_bytes=True,
                        _environment=environment, **options)

    def run(
        self,
        args: Sequence[str],
        *,
        cwd: str | os.PathLike[str] | None = None,
        timeout: float | None = None,
        stdin_data: str | bytes | None = None,
        check: bool = True,
        _byte_limit: int | None = None,
        _read_only: bool = False,
        _require_bytes: bool = False,
        _environment: Mapping[str, str] | None = None,
        _owned_sequence_editor=None,
    ) -> GitResult | GitBytesResult:
        """One completion/refusal record per call, including run_bytes.

        Actual process args/results remain in the existing execution path;
        only a fixed-vocabulary operation and completion metadata are handed
        to either observer. Observer failure cannot change the Git result.
        """
        started = time.perf_counter()
        context = current_git_context()
        operation = UNKNOWN_OPERATION
        outcome = GitCommandOutcome.NOT_STARTED
        code, kind = None, "unknown"
        try:
            command = self._build_command(args)
            try:
                operation = safe_git_operation(command[1:])
            except Exception:
                pass
            if (_require_bytes or _byte_limit is not None) and (
                type(_byte_limit) is not int or _byte_limit < 0
            ):
                raise ValueError("Invalid byte output limit")
            result = self._execute(command, cwd=cwd, timeout=timeout,
                                   stdin_data=stdin_data, check=check,
                                   byte_limit=_byte_limit, read_only=_read_only, environment=_environment,
                                   owned_sequence_editor=_owned_sequence_editor)
            if type(result.returncode) is int:
                outcome, code = GitCommandOutcome.EXIT, result.returncode
                try:
                    kind = (classify_command_error(result.stderr, command=result.command).value
                            if code else None)
                except Exception:
                    kind = 'unknown'
            return result
        except GitCommandError as error:
            outcome = GitCommandOutcome.EXIT
            code = error.returncode if type(error.returncode) is int else None
            kind = error.kind.value
            raise
        except GitTimeoutError:
            outcome, kind = GitCommandOutcome.TIMEOUT, "timeout"
            raise
        except GitReadLimitError:
            outcome, kind = GitCommandOutcome.OUTPUT_LIMIT, "output_limit"
            raise
        except GitNotFoundError:
            kind = "git_not_found"
            raise
        except GitLaunchError:
            kind = "git_launch"
            raise
        except (ValueError, TypeError):
            kind = "invalid_request"
            raise
        finally:
            duration = _elapsed_ms(started)
            try:
                entry = GitJournalEntry(
                    completed_at=datetime.now(timezone.utc), duration_ms=duration,
                    context=context, operation=operation, outcome=outcome,
                    exit_code=code, error_kind=kind,
                )
                self._journal.append(entry)
            except BaseException:
                # Preserve the actual Git completion/refusal even if an observer fails.
                pass
            try:
                log_diagnostic(operation.type_name, duration_ms=duration, outcome=outcome,
                               returncode=code, kind=kind)
            except BaseException:
                pass

    def _execute(
        self, command: list[str], *, cwd, timeout, stdin_data, check,
        byte_limit: int | None, read_only: bool, environment: Mapping[str, str] | None,
        owned_sequence_editor=None,
    ) -> GitResult | GitBytesResult:
        working_dir = self._validate_cwd(cwd, command)
        kwargs: dict[str, Any] = {
            "cwd": working_dir,
            "env": {**(os.environ if environment is None else environment), **GIT_ENV_OVERRIDES},
            "stdout": subprocess.PIPE,
            "stderr": subprocess.PIPE,
            "timeout": self._default_timeout if timeout is None else timeout,
            "shell": False,
        }
        if owned_sequence_editor is not None:
            from git_visualizer.infrastructure.git.interactive_rebase import OwnedSequenceEditor, OwnedCommitEditor
            if type(owned_sequence_editor) not in (OwnedSequenceEditor, OwnedCommitEditor) or read_only:
                raise ValueError("Invalid internal Git editor scope")
            kwargs["env"].update(owned_sequence_editor.environment_for(command[1:], working_dir))
        if read_only:
            kwargs["env"].update(GIT_OPTIONAL_LOCKS="0", GIT_NO_LAZY_FETCH="1",
                                 GIT_ALLOW_PROTOCOL="")
        if byte_limit is not None:
            kwargs["_output_limit"] = byte_limit
        if stdin_data is None:
            kwargs["stdin"] = subprocess.DEVNULL
        else:
            kwargs["input"] = (
                stdin_data.encode("utf-8") if isinstance(stdin_data, str) else stdin_data
            )
        if sys.platform == "win32":
            kwargs["creationflags"] = getattr(
                subprocess, "CREATE_NO_WINDOW", _WINDOWS_CREATE_NO_WINDOW
            )

        try:
            completed = self._process_runner(command, **kwargs)
        except subprocess.TimeoutExpired as exc:
            stdout = "" if byte_limit is not None else _decode(exc.stdout)
            stderr = _decode(exc.stderr)
            if byte_limit is not None:
                stderr = redact(stderr)
            raise GitTimeoutError(
                exc.timeout, command=command, stdout=stdout, stderr=stderr,
            ) from exc
        except FileNotFoundError as exc:
            raise GitNotFoundError(self._executable, command=command) from exc
        except (OSError, ValueError) as exc:
            raise GitLaunchError(f"Failed to start Git process: {exc}", command=command) from exc

        if byte_limit is not None:
            raw = completed.stdout or b""
            stderr = redact(_decode(completed.stderr))
            if len(raw) > byte_limit:
                raise GitReadLimitError(byte_limit, "bytes", command=command)
            if check and completed.returncode:
                raise GitCommandError(completed.returncode, command=command, stderr=stderr)
            return GitBytesResult(command=tuple(command), returncode=completed.returncode,
                                  stdout=raw, stderr=stderr)
        result = GitResult(
            command=tuple(command),
            returncode=completed.returncode,
            stdout=_decode(completed.stdout),
            stderr=_decode(completed.stderr),
            raw_stdout=(completed.stdout if isinstance(completed.stdout, bytes)
                        and ("--name-status" in command or "for-each-ref" in command) else None),
        )
        if check and result.returncode != 0:
            raise GitCommandError(
                result.returncode, command=command, stdout=result.stdout, stderr=result.stderr,
            )
        return result

    @staticmethod
    def _run_process(
        command: list[str], *, timeout: float | None, input: bytes | None = None, **kwargs: Any
    ) -> subprocess.CompletedProcess[bytes]:
        if input is not None and kwargs.get('_output_limit') is not None:
            # Bounded output uses wait/poll rather than communicate. Feed raw
            # NUL-delimited input through a closed, seekable temporary stream.
            with TemporaryFile() as source:
                source.write(input)
                source.seek(0)
                kwargs['stdin'] = source
                return GitRunner._run_process(command, timeout=timeout, **kwargs)
        limit = kwargs.pop("_output_limit", None)
        if input is not None:
            kwargs["stdin"] = subprocess.PIPE
        if sys.platform == "win32":
            return GitRunner._run_windows(command, timeout, input, kwargs, limit)
        if limit is not None:
            # Spool to bounded reads rather than retaining unbounded pipe output.
            with TemporaryFile() as stdout, TemporaryFile() as stderr:
                kwargs.update(stdout=stdout, stderr=stderr)
                with subprocess.Popen(command, start_new_session=True, **kwargs) as process:
                    try:
                        GitRunner._wait_bounded(process, stdout, timeout, limit, command)
                    except (subprocess.TimeoutExpired, GitReadLimitError) as error:
                        try:
                            os.killpg(process.pid, signal.SIGKILL)
                        except ProcessLookupError:
                            pass
                        process.wait(timeout=_TREE_CLEANUP_TIMEOUT_SECONDS)
                        stderr.seek(0)
                        if isinstance(error, subprocess.TimeoutExpired):
                            error.output, error.stderr = b"", stderr.read(65536)
                        raise
                    stdout.seek(0)
                    stderr.seek(0)
                    return subprocess.CompletedProcess(command, process.returncode,
                                                       stdout.read(limit + 1), stderr.read(65536))
        with subprocess.Popen(command, start_new_session=True, **kwargs) as process:
            try:
                stdout, stderr = process.communicate(input, timeout=timeout)
            except subprocess.TimeoutExpired as error:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except ProcessLookupError:
                    pass
                try:
                    error.output, error.stderr = process.communicate(timeout=_TREE_CLEANUP_TIMEOUT_SECONDS)
                except subprocess.TimeoutExpired:
                    pass
                raise
            return subprocess.CompletedProcess(command, process.returncode, stdout, stderr)

    @staticmethod
    def _run_windows(
        command: list[str], timeout: float | None, input_data: bytes | None, kwargs: dict[str, Any],
        output_limit: int | None = None,
    ) -> subprocess.CompletedProcess[bytes]:
        # A missing Job is a refusal before creation, not permission to run
        # an uncontained Git. One owned suspended child, no automatic retry.
        job = WindowsJob()
        process = None
        try:
            with ExitStack() as stack:
                stdout = stack.enter_context(TemporaryFile())
                stderr = stack.enter_context(TemporaryFile())
                # A seekable, already populated stdin avoids any pipe/EOF wait.
                # Bounded raw calls may already supply this exact temporary file.
                if input_data is not None:
                    stdin = stack.enter_context(TemporaryFile())
                    stdin.write(input_data)
                    stdin.seek(0)
                else:
                    stdin = kwargs.get("stdin", subprocess.DEVNULL)
                    if stdin == subprocess.DEVNULL:
                        stdin = stack.enter_context(open(os.devnull, "rb"))
                process = create_suspended(
                    command, stdin=stdin, stdout=stdout, stderr=stderr,
                    cwd=kwargs["cwd"], env=kwargs["env"], flags=kwargs["creationflags"],
                )
                contained = False
                try:
                    job.assign_handle(process.handle)
                    contained = True
                    process.resume()
                    if output_limit is None:
                        process.wait(timeout)
                    else:
                        GitRunner._wait_bounded(process, stdout, timeout, output_limit, command)
                except subprocess.TimeoutExpired as error:
                    GitRunner._terminate_owned_windows(process, job, contained=contained)
                    stdout.seek(0)
                    stderr.seek(0)
                    error.output = stdout.read() if output_limit is None else b""
                    error.stderr = stderr.read() if output_limit is None else stderr.read(65536)
                    raise
                except BaseException:
                    GitRunner._terminate_owned_windows(process, job, contained=contained)
                    raise

                # Only a successfully completed, explicitly native transport
                # may leave its sanctioned credential helper detached. A local
                # or guarded read never intentionally leaves an owned child.
                if process.returncode == 0 and _native_transport_detach(command, kwargs["env"]):
                    try:
                        job.allow_remaining_processes()
                    except OSError:
                        pass  # retaining KILL_ON_JOB_CLOSE is fail-closed
                job.close()
                stdout.seek(0)
                stderr.seek(0)
                return subprocess.CompletedProcess(
                    command, process.returncode,
                    stdout.read() if output_limit is None else stdout.read(output_limit + 1),
                    stderr.read() if output_limit is None else stderr.read(65536),
                )
        finally:
            job.close()
            if process is not None:
                process.close()

    @staticmethod
    def _terminate_owned_windows(process, job, *, contained: bool) -> None:
        """Terminate the exact owned root/tree; works even before assignment."""
        job.close()
        if process.poll() is not None:
            return
        try:
            if not contained:
                process.kill()
            # CloseHandle on a verified Job initiates termination asynchronously.
            # Wait for the owned root before trying to terminate it a second time.
            process.wait(timeout=_TREE_CLEANUP_TIMEOUT_SECONDS)
        except (OSError, subprocess.TimeoutExpired):
            if process.poll() is None:
                # Emergency cleanup only, never a reason to start uncontained.
                # The owned process handle remains open until cleanup ends.
                GitRunner._taskkill_tree(process.pid)
                process.kill()
                process.wait(timeout=_TREE_CLEANUP_TIMEOUT_SECONDS)

    @staticmethod
    def _wait_bounded(process, stdout, timeout, limit, command):
        """Stop an overlong raw read promptly; raw requests have closed stdin."""
        deadline = None if timeout is None else time.monotonic() + timeout
        while True:
            if os.fstat(stdout.fileno()).st_size > limit:
                raise GitReadLimitError(limit, "bytes", command=command)
            if process.poll() is not None:
                return
            remaining = 0.05 if deadline is None else deadline - time.monotonic()
            if remaining <= 0:
                raise subprocess.TimeoutExpired(command, timeout)
            try:
                process.wait(timeout=min(0.05, remaining))
            except subprocess.TimeoutExpired:
                continue

    @staticmethod
    def _taskkill_tree(pid: int) -> None:
        taskkill = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "taskkill.exe")
        try:
            subprocess.run(
                [taskkill, "/PID", str(pid), "/T", "/F"],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=_WINDOWS_CREATE_NO_WINDOW,
                timeout=_TREE_CLEANUP_TIMEOUT_SECONDS,
                check=True,
                shell=False,
            )
        except (OSError, subprocess.SubprocessError) as error:
            pass  # do not log process exceptions

    def _executable_identity(self):
        if not self._native_process_runner or sys.platform != "win32":
            return None
        try:
            from pathlib import Path
            path = Path(resolve_executable(self._executable))
            def identity(candidate):
                info = candidate.stat()
                if not info.st_ino:
                    raise OSError("Unidentified executable")
                return (os.path.normcase(str(candidate.resolve(strict=True))),
                        info.st_dev, info.st_ino, info.st_size,
                        info.st_mtime_ns, info.st_ctime_ns,
                        getattr(info, "st_birthtime_ns", None))
            # Git for Windows cmd/bin/git.exe is a shim (often hardlinked),
            # not the installed interpreter. A Git upgrade can replace
            # mingw64/ucrt64/bin/git.exe while the shim's stamp stays equal.
            if path.parent.name.lower() in ("cmd", "bin") and path.parent.parent.name.lower() not in ("mingw64", "ucrt64", "mingw32"):
                root = path.parent.parent
                actual = [root / layout / "bin" / "git.exe"
                          for layout in ("ucrt64", "mingw64", "mingw32")
                          if (root / layout / "bin" / "git.exe").is_file()]
                if len(actual) != 1:
                    return None  # unknown wrapper: always perform real probe
                return identity(path), identity(actual[0])
            if (path.parent.name.lower() == "bin" and
                    path.parent.parent.name.lower() in ("mingw64", "ucrt64", "mingw32")):
                return (identity(path),)
            return None
        except OSError:
            return None

    def probe_no_lazy_fetch(self, *, cwd, timeout):
        """Cache only a proved immutable executable capability, not repo data."""
        key = self._executable_identity()
        if key is not None:
            with self._capability_lock:
                cached = self._no_lazy_capability
                if cached is not None and cached[0] == key:
                    return cached[2]
        support = self.run_bytes(["--no-lazy-fetch", "--version"], cwd=cwd,
                                 timeout=timeout, max_bytes=65536, check=False)
        if key is None:
            return support
        version = None
        if support.returncode == 0:
            version = _decode(support.stdout)
        elif support.returncode == 129 and "unknown option" in support.stderr.lower():
            # Store a negative capability only with an actual, identified
            # version of the same executable.
            try:
                version_result = self.run_bytes(["--version"], cwd=cwd, timeout=timeout,
                                                max_bytes=65536)
                version = _decode(version_result.stdout)
            except (GitCommandError, GitReadLimitError, GitTimeoutError, GitLaunchError, GitNotFoundError):
                return support
        if version and _VERSION_PATTERN.search(version) and self._executable_identity() == key:
            with self._capability_lock:
                self._no_lazy_capability = (key, version, support)
        return support

    def get_version(self) -> GitVersion:
        """Возвращает версию Git; одновременно служит проверкой наличия Git в системе.

        :raises GitNotFoundError: Git не найден либо вывод ``--version`` не похож на Git.
        """
        result = self.run(["--version"])
        match = _VERSION_PATTERN.search(result.stdout)
        if match is None:
            raise GitNotFoundError(
                self._executable,
                command=result.command,
                message=(
                    f"{self._executable!r} does not look like Git: "
                    f"unexpected output of --version: {result.stdout.strip()!r}"
                ),
            )
        major, minor, patch = match.groups()
        return GitVersion(
            major=int(major),
            minor=int(minor),
            patch=int(patch or 0),
            raw=result.stdout.strip(),
        )

    def _build_command(self, args: Sequence[str]) -> list[str]:
        # Строка — тоже последовательность: без этой проверки "status" превратилась бы
        # в аргументы "s", "t", "a"... Аргументы всегда передаются списком.
        if isinstance(args, (str, bytes)):
            raise TypeError("Git arguments must be a sequence of strings, not a single string")
        arguments = list(args)
        for argument in arguments:
            if not isinstance(argument, str):
                raise TypeError(
                    f"Git argument must be str, got {type(argument).__name__}: {argument!r}"
                )
        return [self._executable, *arguments]

    @staticmethod
    def _validate_cwd(cwd: str | os.PathLike[str] | None, command: list[str]) -> str | None:
        if cwd is None:
            return None
        path = os.fspath(cwd)
        # Проверка заранее нужна, чтобы отличить неверный каталог от отсутствующего Git:
        # в обоих случаях ОС сообщает FileNotFoundError.
        if not os.path.isdir(path):
            raise GitLaunchError(
                f"Working directory does not exist or is not a directory: {path}",
                command=command,
            )
        return path



def _native_transport_detach(command: Sequence[str], environment: Mapping[str, str]) -> bool:
    if environment.get("GIT_ALLOW_PROTOCOL") == "":
        return False
    tokens = iter(command[1:])
    for arg in tokens:
        if arg in ("-c", "-C", "--git-dir", "--work-tree", "--namespace", "--config-env"):
            if next(tokens, None) is None:
                return False
        elif arg in ("--no-optional-locks", "--no-pager", "--no-lazy-fetch",
                     "--no-replace-objects", "--literal-pathspecs"):
            continue
        elif arg.startswith(("--git-dir=", "--work-tree=", "--namespace=", "--config-env=")):
            continue
        else:
            return arg in ("clone", "fetch", "pull", "push")
    return False

def _elapsed_ms(started: float) -> int:
    """Миллисекунды с момента ``started`` (для журнала; не меньше нуля)."""
    return max(0, int((time.perf_counter() - started) * 1000))


def _decode(data: bytes | str | None) -> str:
    """Декодирует вывод процесса как UTF-8 (ТЗ 9.1).

    Вывод читается как байты, а не в текстовом режиме: иначе были бы потеряны
    символы ``\\r`` (CRLF в diff). Недопустимые байты заменяются на U+FFFD.
    """
    if data is None:
        return ""
    if isinstance(data, str):
        return data
    return data.decode("utf-8", errors="replace")
