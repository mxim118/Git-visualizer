"""Only two native common-local config keys; exact proof and reconciliation.

No full config, origin path, arbitrary value, include file bytes or secret is
returned. The app lock protects participating worktrees, not external Git.
"""
from git_visualizer.localization import tr
import hashlib
from pathlib import Path
import re
from time import monotonic

from git_visualizer.domain.models.git_config import (
    ConfigApplyResult, ConfigKey, ConfigKind, ConfigObservation, ConfigPlan, ConfigRefusal,
    ConfigRow, ConfigSnapshot, LogDate, native_value, validate_plan,
)
from git_visualizer.infrastructure.git.git_errors import GitError, GitEnvironmentUnverified, GitReadLimitError, GitTimeoutError
from git_visualizer.infrastructure.git.replay_safety import local_environment
from git_visualizer.infrastructure.git.repository_location import read_location
from git_visualizer.infrastructure.git.replay_receipt import _check_path
from git_visualizer.infrastructure.git.worktrees import _chain, _link_path, _path_key, _stamp


LIMIT = 32 * 1024
_STALE = "Общий config или его эффективное значение изменились. Перечитайте и подтвердите заново."
_LOCKED = "Обнаружен config.lock. Дождитесь окончания другой записи и перечитайте значения."
_UNSAFE = "Не подтверждён собственный физический common-dir/config или локальная конфигурация."
_ENVIRONMENT = "Среда запуска содержит неподтверждённые параметры Git. Для локальной проверки откройте приложение из обычного терминала; защита не отключается."
_UNCONFIRMED = "Результат Git Config не подтверждён. Перечитайте состояние; автоматического повтора или отката не будет."


def refuse(message):
    raise ConfigRefusal(message)


def parse_values(result):
    """Distinguish rc=1/missing from rc=0/empty string and strict NUL rows."""
    raw = result.stdout
    if len(raw) > LIMIT:
        refuse(tr('Превышен предел 32 КиБ вывода Git Config.'))
    if result.returncode == 1 and not raw and not result.stderr:
        return ()
    if result.returncode != 0 or result.stderr or not raw or not raw.endswith(b"\0"):
        refuse(tr('Не удалось однозначно прочитать разрешённые значения Git Config.'))
    return tuple(raw[:-1].split(b"\0"))


def observation(key, values, *, local):
    evidence = hashlib.sha256(b"\0".join(values) + (b"\0" if values else b"")).hexdigest()
    count, value = len(values), None
    if not values:
        kind = ConfigKind.ABSENT
    elif local and count > 1:
        kind = ConfigKind.DUPLICATE
    elif values[-1] == b"":
        kind = ConfigKind.EMPTY
    elif key is ConfigKey.DIFF_CONTEXT and re.fullmatch(rb"(?:0|[1-9][0-9]?)", values[-1]):
        kind, value = ConfigKind.VALID, int(values[-1])
    elif key is ConfigKey.LOG_DATE:
        try:
            value = LogDate(values[-1].decode("ascii", "strict"))
            kind = ConfigKind.VALID
        except (ValueError, UnicodeError):
            kind = ConfigKind.UNSUPPORTED
    else:
        kind = ConfigKind.UNSUPPORTED
    return ConfigObservation(count=count, kind=kind, value=value, evidence=evidence)


def parse_row(key, local_result, effective_all, effective_get):
    local, effective, last = map(parse_values, (local_result, effective_all, effective_get))
    if (len(last) > 1 or bool(effective) != bool(last)
            or effective and effective[-1] != last[0]):
        refuse(tr('Эффективное значение изменилось во время чтения. Перечитайте Git Config.'))
    # Effective includes the exact local key; an impossible difference is
    # uncertainty rather than an invented scope or fallback.
    remaining = iter(effective)
    if not all(any(item == expected for item in remaining) for expected in local):
        refuse(tr('Не подтверждён источник эффективного Git Config.'))
    return ConfigRow(key=key, local=observation(key, local, local=True),
                     effective=observation(key, effective, local=False))


def _remain(deadline):
    remaining = deadline - monotonic()
    if remaining <= 0:
        refuse(tr('Истёк общий предел времени Git Config (30 с).'))
    return remaining


class _BoundedRunner:
    def __init__(self, runner, deadline):
        self.runner, self.deadline = runner, deadline

    def run_bytes(self, args, **kwargs):
        available = _remain(self.deadline)
        kwargs["timeout"] = min(kwargs.get("timeout") or available, available)
        kwargs["environment"] = local_environment()
        return self.runner.run_bytes(args, **kwargs)


class GitConfigStorage:
    def __init__(self, runner, path: Path):
        self.runner, self.path = runner, path

    def _raw(self, args, deadline, *, read_only=True, check=True, limit=LIMIT):
        return self.runner.run_bytes(args, cwd=self.path, timeout=_remain(deadline), max_bytes=limit,
                                     read_only=read_only, check=check, environment=local_environment())

    def _location(self, deadline):
        return read_location(_BoundedRunner(self.runner, deadline), self.path)

    def _physical(self, location, deadline):
        if self._location(deadline) != location or location.worktree.path != self.path.resolve(strict=True):
            refuse(tr(_STALE))
        for directory in (location.worktree, location.git_dir, location.common_dir):
            if directory.path.drive.startswith("\\\\") or _chain(directory.path) != directory:
                refuse(tr(_UNSAFE))
        # rev-parse confirms the path selected by Git. No --file write to an
        # arbitrary caller path or to config.worktree, no read of file bytes.
        actual = self._raw(["rev-parse", "--git-path", "config"], deadline, limit=65536).stdout
        if not actual.endswith(b"\n") or b"\n" in actual[:-1] or b"\0" in actual:
            refuse(tr(_UNSAFE))
        value = actual[:-1].removesuffix(b"\r").decode("utf-8", "strict")
        if not value or any(ord(c) < 32 for c in value):
            refuse(tr(_UNSAFE))
        expected = location.common_dir.path / "config"
        if _path_key(_link_path(self.path, value)) != _path_key(expected):
            refuse(tr(_UNSAFE))
        return expected

    @staticmethod
    def _file_state(path):
        # Never read the rest of the config file, credentials, includes, or
        # lock contents; only filesystem identity/stamp and exact allowed keys.
        stamp = _stamp(_check_path(path))
        try:
            path.with_name("config.lock").lstat()
        except FileNotFoundError:
            locked = False
        else:
            locked = True
        return stamp, locked

    def _read(self, deadline, *, expected_location=None):
        local_environment()
        source = self._location(deadline)
        if expected_location is not None and source != expected_location:
            refuse(tr(_STALE))
        config = self._physical(source, deadline)
        stamp, locked = self._file_state(config)
        rows = []
        output_size = 0
        for key in ConfigKey:
            local = self._raw(["config", "--local", "--no-includes", "--null", "--get-all", key.value],
                              deadline, check=False)
            all_values = self._raw(["config", "--includes", "--null", "--get-all", key.value],
                                   deadline, check=False)
            effective = self._raw(["config", "--includes", "--null", "--get", key.value],
                                 deadline, check=False)
            output_size += sum(len(x.stdout) for x in (local, all_values, effective))
            if output_size > LIMIT:
                refuse(tr('Превышен суммарный предел 32 КиБ Git Config.'))
            rows.append(parse_row(key, local, all_values, effective))
        if self._physical(source, deadline) != config or self._file_state(config) != (stamp, locked):
            refuse(tr(_STALE))
        return ConfigSnapshot(source=source, rows=tuple(rows), config_stamp=stamp, locked=locked)

    def read(self, *, timeout=30, expected_location=None):
        deadline = monotonic() + min(timeout, 30)
        try:
            return self._read(deadline, expected_location=expected_location)
        except (OSError, ValueError, UnicodeError, GitError) as error:
            if isinstance(error, ConfigRefusal):
                raise
            if isinstance(error, GitEnvironmentUnverified):
                raise ConfigRefusal(tr(_ENVIRONMENT)) from None
            if isinstance(error, GitTimeoutError):
                raise ConfigRefusal(tr('Истёк общий предел времени Git Config (30 с).')) from None
            if isinstance(error, GitReadLimitError):
                raise ConfigRefusal(tr('Превышен предел вывода Git Config; снимок не подтверждён.')) from None
            raise ConfigRefusal(tr(_UNSAFE)) from None

    def apply(self, plan, *, timeout=30, pre_write_check=None):
        row = validate_plan(plan)  # Reject forged keys/values before any command.
        deadline = monotonic() + min(timeout, 30)
        source = plan.snapshot.source
        try:
            live = self._read(deadline, expected_location=source)
            if live.locked:
                return ConfigApplyResult(snapshot=live, verified=False, message=tr(_LOCKED))
            if live != plan.snapshot:
                return ConfigApplyResult(snapshot=live, verified=False, message=tr(_STALE))
            if plan.value is not None and row.local.value == plan.value and row.local.kind is ConfigKind.VALID:
                return ConfigApplyResult(snapshot=live, verified=True, message=tr('Локальное значение уже установлено. Записи не было.'))
            config = self._physical(source, deadline)
            if self._file_state(config) != (live.config_stamp, False):
                refuse(tr(_STALE))
        except (OSError, ValueError, UnicodeError, GitError) as error:
            reason = (str(error) if isinstance(error, ConfigRefusal) else
                      tr(_ENVIRONMENT) if isinstance(error, GitEnvironmentUnverified) else tr(_UNSAFE))
            return ConfigApplyResult(snapshot=None, verified=False, message=reason)

        # The common-dir reservation is held by Presentation across read,
        # native writer and post-read. The OS-native config.lock is acquired
        # by Git, not us; no CAS promise against an external Git after proof.
        if pre_write_check is not None:
            pre_write_check()
        argv = ["config", "--local", "--no-includes"]
        if plan.value is None:
            argv += ["--unset", plan.key.value]
        else:
            argv += [plan.key.value, native_value(plan.key, plan.value)]
        writer_ok = False
        try:
            result = self._raw(argv, deadline, read_only=False, check=False)
            writer_ok = result.returncode == 0
        except (OSError, ValueError, GitError):
            # One possible writer invocation; never repeat/restore a file.
            pass
        try:
            after = self._read(deadline, expected_location=source)
        except (OSError, ValueError, UnicodeError, GitError):
            return ConfigApplyResult(snapshot=None, verified=False, message=tr(_UNCONFIRMED), writer_attempted=True)
        target = after.row(plan.key).local
        expected = (target.kind is ConfigKind.ABSENT if plan.value is None else
                    target.kind is ConfigKind.VALID and target.value == plan.value and target.count == 1)
        other = all(after.row(k).local == live.row(k).local and after.row(k).effective == live.row(k).effective
                    for k in ConfigKey if k is not plan.key)
        if not writer_ok or not expected or not other or after.locked:
            return ConfigApplyResult(snapshot=after, verified=False, message=tr(_LOCKED) if after.locked else tr(_UNCONFIRMED), writer_attempted=True)
        return ConfigApplyResult(snapshot=after, verified=True,
                                 message=tr('Локальное значение сохранено. Эффективное значение перечитано.'), writer_attempted=True)
