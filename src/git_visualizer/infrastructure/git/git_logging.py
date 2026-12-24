"""Safe fixed-metadata Git diagnostics; redaction helper retained only for explicit errors."""

from __future__ import annotations

import logging
import os
import re
import sys
import threading
from collections.abc import Sequence
from typing import Final

from git_visualizer.infrastructure.git.git_errors import GitErrorKind, classify_command_error
from git_visualizer.infrastructure.git.safe_operation import TYPE_NAMES, safe_git_operation
from git_visualizer.domain.models.git_journal import GitCommandOutcome

LOGGER_NAME: Final = "git_visualizer.git"

# userinfo в URL: ``scheme://user:password@host/...`` -> ``scheme://***@host/...``.
# SSH-адреса вида ``git@host:path/repo.git`` под шаблон не попадают.
_URL_USERINFO = re.compile(r"(?P<scheme>[A-Za-z][A-Za-z0-9+.-]*://)(?P<userinfo>[^/\s@]+)@")

# Значения секретных query-параметров: ``?token=...`` -> ``?token=***``.
_SECRET_QUERY_PARAMETER = re.compile(
    r"(?P<prefix>[?&;])(?P<name>token|access_token|private_token)=(?P<value>[^&\s#\"'<>]*)",
    re.IGNORECASE,
)

_logger = logging.getLogger(LOGGER_NAME)
# Библиотечный логгер не должен писать в stderr через lastResort, пока
# приложение не вызвало setup_logging().
_logger.addHandler(logging.NullHandler())

_warning_lock = threading.Lock()
_warning_emitted = False


def git_subcommand(args: Sequence[str]) -> str:
    """Fixed diagnostic type, never an arbitrary first non-option argument."""
    return safe_git_operation(args).type_name


def redact(text: str) -> str:
    """Маскирует секреты в тексте, не меняя остального содержимого.

    * userinfo в URL (логин и пароль) заменяется на ``***``;
    * значения query-параметров ``token``, ``access_token`` и ``private_token``
      заменяются на ``***``.

    HTTPS-адрес без userinfo, SSH-адрес ``git@host:path/repo.git`` и локальный
    путь не изменяются.
    """
    if not text:
        return text

    redacted = _URL_USERINFO.sub(
        lambda match: f"{match.group('scheme')}***@",
        text,
    )
    return _SECRET_QUERY_PARAMETER.sub(
        lambda match: f"{match.group('prefix')}{match.group('name')}=***",
        redacted,
    )


_SAFE_KINDS = {kind.value: kind.value for kind in GitErrorKind}
_SAFE_KINDS.update({k: k for k in (
    "git_launch", "git_not_found", "timeout", "output_limit", "invalid_request", "unknown",
)})


def log_diagnostic(
    operation_type: str, *, duration_ms: int, outcome: GitCommandOutcome,
    returncode: int | None, kind: str | None,
) -> None:
    """Separate rotated file: only fixed diagnostic metadata, never UI rows."""
    try:
        operation = next((name for name in TYPE_NAMES if name == operation_type), "unknown")
        category = _SAFE_KINDS.get(kind, "unknown") if kind is not None else None
        code = str(returncode) if type(returncode) is int else "none"
        status = outcome if isinstance(outcome, GitCommandOutcome) else GitCommandOutcome.NOT_STARTED
        level = (logging.INFO if status is GitCommandOutcome.EXIT and returncode == 0
                 else logging.WARNING if status is GitCommandOutcome.EXIT else logging.ERROR)
        fields = [
            f"git {operation}",
            f"duration_ms={max(0, duration_ms) if type(duration_ms) is int else 0}",
            f"outcome={status.value}",
            f"exit={code}",
        ]
        if category:
            fields.append(f"kind={category}")
        _logger.log(level, " ".join(fields))
    except Exception:
        _warn_once("Git Visualizer: failed to write a Git log record; "
                   "the operation continues without that record.")


def log_git_call(args: Sequence[str], *, cwd: str | os.PathLike[str] | None,
                 duration_ms: int, returncode: int, stdin_used: bool, stderr: str = "") -> None:
    """Compatibility entry: discard cwd/stdin/output after classifying the result."""
    kind = classify_command_error(stderr, command=args).value if returncode else None
    log_diagnostic(git_subcommand(args), duration_ms=duration_ms,
                   outcome=GitCommandOutcome.EXIT, returncode=returncode, kind=kind)


def log_git_failure(args: Sequence[str], *, cwd: str | os.PathLike[str] | None,
                    duration_ms: int, kind: str, stdin_used: bool, stderr: str = "") -> None:
    outcome = {"timeout": GitCommandOutcome.TIMEOUT,
               "output_limit": GitCommandOutcome.OUTPUT_LIMIT}.get(kind, GitCommandOutcome.NOT_STARTED)
    log_diagnostic(git_subcommand(args), duration_ms=duration_ms,
                   outcome=outcome, returncode=None, kind=kind)


def _warn_once(message: str) -> None:
    global _warning_emitted

    with _warning_lock:
        if _warning_emitted:
            return
        _warning_emitted = True

    stream = sys.stderr
    if stream is None:
        return
    try:
        print(message, file=stream)
        stream.flush()
    except Exception:
        # В оконном приложении stderr может отсутствовать.
        pass
