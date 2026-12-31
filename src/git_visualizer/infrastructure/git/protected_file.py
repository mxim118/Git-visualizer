"""Pinned, no-follow Windows I/O for worktree files (decision 119).

ReplaceFileW has documented partial failure outcomes. Never assume that a
reported failure means rollback, and never write over an unrecognised file.
"""
from git_visualizer.localization import tr
import ctypes
import hashlib
from dataclasses import dataclass
import os
import struct
import uuid
from contextlib import ExitStack, contextmanager
from ctypes import wintypes as w
from pathlib import Path

from git_visualizer.domain.models.worktree_file import BYTE_LIMIT, ProtectedFileError, FileProof

_READ, _WRITE, _READ_CONTROL = 0x80000000, 0x40000000, 0x20000
_DIR, _REPARSE = 0x10, 0x400
_OPEN_REPARSE, _BACKUP = 0x00200000, 0x02000000


class _Info(ctypes.Structure):
    _fields_ = [("attrs", w.DWORD), ("created", w.FILETIME), ("accessed", w.FILETIME),
                ("modified", w.FILETIME), ("volume", w.DWORD), ("size_hi", w.DWORD),
                ("size_lo", w.DWORD), ("links", w.DWORD), ("file_hi", w.DWORD),
                ("file_lo", w.DWORD)]


class _BasicInfo(ctypes.Structure):
    _fields_ = [("created", ctypes.c_longlong), ("accessed", ctypes.c_longlong),
                ("modified", ctypes.c_longlong), ("changed", ctypes.c_longlong),
                ("attrs", w.DWORD)]


class _SA(ctypes.Structure):
    _fields_ = [("len", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]


def _api():
    if os.name != "nt":
        raise ProtectedFileError(tr('Безопасное сохранение доступно только в Windows.'))
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    a = ctypes.WinDLL("advapi32", use_last_error=True)
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(_SA), w.DWORD, w.DWORD, w.HANDLE]
    k.CreateFileW.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    k.GetFileInformationByHandle.argtypes = [w.HANDLE, ctypes.POINTER(_Info)]
    k.ReadFile.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p]
    k.WriteFile.argtypes = k.ReadFile.argtypes
    k.FlushFileBuffers.argtypes = [w.HANDLE]
    k.SetFilePointerEx.argtypes = [w.HANDLE, ctypes.c_longlong, ctypes.c_void_p, w.DWORD]
    k.SetFileInformationByHandle.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD]
    k.ReplaceFileW.argtypes = [w.LPCWSTR, w.LPCWSTR, w.LPCWSTR, w.DWORD, ctypes.c_void_p, ctypes.c_void_p]
    a.GetSecurityInfo.argtypes = [w.HANDLE, w.DWORD, w.DWORD, ctypes.c_void_p, ctypes.c_void_p,
                                  ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(ctypes.c_void_p)]
    a.GetSecurityInfo.restype = w.DWORD
    a.GetSecurityDescriptorLength.argtypes = [ctypes.c_void_p]
    a.GetSecurityDescriptorLength.restype = w.DWORD
    k.LocalFree.argtypes = [ctypes.c_void_p]
    k.LocalFree.restype = ctypes.c_void_p
    return k, a


def _ok(result):
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())


def _info(k, handle):
    info = _Info()
    _ok(k.GetFileInformationByHandle(handle, ctypes.byref(info)))
    identity = (info.volume, info.file_hi, info.file_lo)
    if not any(identity[1:]):
        raise ProtectedFileError(tr('Невозможно установить физическую идентичность файла.'))
    return info, identity


def _dacl(k, a, handle):
    # SE_FILE_OBJECT preserves the filesystem's inheritance semantics. The
    # generic kernel-object API can present inherited ACEs as explicit ones.
    sd = ctypes.c_void_p()
    error = a.GetSecurityInfo(handle, 1, 7, None, None, None, None, ctypes.byref(sd))
    if error:
        raise ctypes.WinError(error)
    try:
        size = a.GetSecurityDescriptorLength(sd)
        if not 0 < size <= 256 * 1024:
            raise ProtectedFileError(tr('Невозможно проверить DACL файла.'))
        raw = ctypes.string_at(sd, size)
        revision, _, flags, owner, group, _, acl = struct.unpack_from("<BBHIIII", raw)
        if revision != 1 or not flags & 0x8000 or not owner or not group:
            raise ProtectedFileError(tr('Невозможно сопоставить дескриптор безопасности.'))
        # GetSecurityInfo may lay out a self-relative descriptor differently
        # and Windows sets SE_DACL_AUTO_INHERITED when it recalculates inherited
        # ACEs. Compare the real owner/group, protection, ordered ACEs and
        # their actual inheritance flags, not these packing/bookkeeping details.
        def sid(pos):
            return raw[pos:pos+8+4*raw[pos+1]]
        o, g = sid(owner), sid(group)
        dacl = raw[acl:acl+int.from_bytes(raw[acl+2:acl+4], "little")] if acl else b""
        return (struct.pack("<BBHIIII", 1, 0, 0x8000 | (flags & 0x1004), 20, 20+len(o), 0,
                            20+len(o)+len(g) if acl else 0) + o + g + dacl)
    finally:
        k.LocalFree(sd)


@contextmanager
def _handle(k, path, *, directory=False, create_acl=None, create=False, deleting=False, stable=False, installed_executable=False):
    if stable and directory:
        raise ValueError("Stable file handle requested for directory")
    if create_acl is not None:
        sd = ctypes.create_string_buffer(create_acl)
        sa = _SA(ctypes.sizeof(_SA), ctypes.addressof(sd), False)
    access = 0 if directory else _READ | _READ_CONTROL
    # Ancestors stay open without FILE_SHARE_DELETE across the operation.
    share = 3 if directory else 7
    if stable:
        share = 1  # hold source against external writes/renames/deletions
    if deleting:
        access |= 0x10000  # DELETE; deny concurrent writes/renames to this file.
        share = 1
    if create or create_acl is not None:
        access |= _WRITE
        share = 1
    h = k.CreateFileW(str(path), access, share, ctypes.byref(sa) if create_acl is not None else None,
                      1 if create or create_acl is not None else 3, _OPEN_REPARSE | (_BACKUP if directory else 0), None)
    if h == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        info, key = _info(k, h)
        if info.attrs & _REPARSE or bool(info.attrs & _DIR) != directory:
            raise ProtectedFileError(tr('Ссылка, junction/reparse или иной тип файла не поддерживается.'))
        if not directory and info.links != 1 and not (installed_executable and stable):
            raise ProtectedFileError(tr('Редактор не изменяет файл с несколькими жёсткими ссылками.'))
        yield h, info, key
    finally:
        k.CloseHandle(h)


def checked_target(root: Path, relative: str):
    parts = relative.split("/")
    if (not root.is_absolute() or root.drive.startswith("\\\\") or not relative or "\\" in relative or "\x00" in relative
            or any(p in {"", ".", ".."} or p.casefold() == ".git" or p.endswith((" ", "."))
                   or '<' in p or '>' in p or ':' in p or any(ord(c) < 32 for c in p)
                   or (os.path.isreserved(p) if hasattr(os.path, "isreserved") else Path(p).is_reserved())
                   for p in parts)):
        raise ProtectedFileError(tr('Неподдерживаемый или неоднозначный путь Windows.'))
    return root.joinpath(*parts)


@contextmanager
def _pinned(path: Path):
    k, a = _api()
    with ExitStack() as stack:
        parents = tuple(stack.enter_context(_handle(k, p, directory=True))[2]
                        for p in reversed(path.parents))
        yield k, a, parents


def _proof(k, a, parents, h, info, key, *, limit=BYTE_LIMIT):
    size = (info.size_hi << 32) + info.size_lo
    if size > limit:
        raise ProtectedFileError(tr('Файл превышает лимит {0} КиБ.', limit // 1024))
    buf, count = ctypes.create_string_buffer(size + 1), w.DWORD()
    _ok(k.ReadFile(h, buf, size + 1, ctypes.byref(count), None))
    if count.value != size:
        raise ProtectedFileError(tr('Размер файла изменился во время чтения.'))
    return FileProof(parents=parents, identity=key, mode=(info.attrs & ~(0x20 | 0x80),),
                     acl=_dacl(k, a, h), data=bytes(buf[:size]))


def _read(k, a, parents, path, *, limit=BYTE_LIMIT):
    with _handle(k, path) as opened:
        return _proof(k, a, parents, *opened, limit=limit)


def _discard(k, a, parents, path, expected, *, inspect=_proof):
    # Do not unlink by name after a separate check: delete this verified
    # handle, with third-party writes/renames held off until it is closed.
    with _handle(k, path, deleting=True) as opened:
        if inspect(k, a, parents, *opened) != expected:
            raise ProtectedFileError(tr('Временная копия изменилась.'))
        disposition = ctypes.c_ubyte(1)
        _ok(k.SetFileInformationByHandle(opened[0], 4, ctypes.byref(disposition), 1))


@contextmanager
def captured_file(path):
    """Pin the reviewed physical parents while Git and the worktree are sampled."""
    try:
        with _pinned(path) as (k, a, parents):
            proof = _read(k, a, parents, path)
            yield proof
            if _read(k, a, parents, path) != proof:
                raise ProtectedFileError(tr('Рабочий файл изменился во время чтения.'))
    except FileNotFoundError as e:
        raise ProtectedFileError(tr('Рабочий файл или его каталог отсутствует; редактор их не создаёт.')) from e


def read_file(path):
    try:
        with _pinned(path) as (k, a, parents):
            return _read(k, a, parents, path)
    except FileNotFoundError as e:
        raise ProtectedFileError(tr('Рабочий файл или его каталог отсутствует; редактор их не создаёт.')) from e


def _replace(k, path, temp, backup):
    # No REPLACEFILE_IGNORE_ACL_ERRORS or REPLACEFILE_IGNORE_MERGE_ERRORS.
    _ok(k.ReplaceFileW(str(path), str(temp), str(backup), 0, None, None))


def _maybe(k, a, parents, path):
    try:
        return _read(k, a, parents, path)
    except FileNotFoundError:
        return None


def write_file(path, original, proposed, validate):
    """Return post-write proof or a specific refusal; only touch owned names."""
    with _pinned(path) as (k, a, parents):
        def fresh():
            if _read(k, a, parents, path) != original:
                raise ProtectedFileError(tr('Файл изменился на диске. Каталог, содержимое, режим или DACL изменились.'))

        fresh()
        if original.data == proposed:
            validate()
            fresh()
            return original
        if original.mode[0] & ~(0x1 | 0x2 | 0x4 | 0x2000):
            raise ProtectedFileError(tr('Особый режим рабочего файла не поддерживается.'))
        if original.mode[0] & 1:
            raise ProtectedFileError(tr('Файл помечен «только для чтения».'))
        token = uuid.uuid4().hex
        temp, backup = (path.with_name(f".gv-{token}.{suffix}") for suffix in ("tmp", "bak"))
        temp_id = None
        attempted = False
        try:
            with _handle(k, temp, create_acl=original.acl) as (h, _, key):
                temp_id = key
                if _dacl(k, a, h) != original.acl:
                    raise ProtectedFileError(tr('Нельзя создать временный файл с теми же правами доступа.'))
                count = w.DWORD()
                _ok(k.WriteFile(h, proposed, len(proposed), ctypes.byref(count), None))
                _ok(k.FlushFileBuffers(h))
                if count.value != len(proposed):
                    raise ProtectedFileError(tr('Временная копия записана не полностью.'))
                if original.mode[0]:
                    mode = _BasicInfo(attrs=original.mode[0] | 0x20)
                    _ok(k.SetFileInformationByHandle(h, 0, ctypes.byref(mode), ctypes.sizeof(mode)))
            staging = _read(k, a, parents, temp)
            if staging.identity != temp_id or staging.data != proposed or _maybe(k, a, parents, backup) is not None:
                raise ProtectedFileError(tr('Временные имена больше не принадлежат этой операции.'))
            validate()  # Git operation, repo, index, available objects and active session
            if _read(k, a, parents, temp) != staging or _maybe(k, a, parents, backup) is not None:
                raise ProtectedFileError(tr('Временные файлы изменились перед заменой.'))
            fresh()     # compare file identity/mode, original bytes and protected DACL last
            attempted = True
            try:
                _replace(k, path, temp, backup)
                error = None
            except OSError as exc:
                error = exc
            final = _maybe(k, a, parents, path)
            previous = _maybe(k, a, parents, backup)
            leftover = _maybe(k, a, parents, temp)
            if (final and final.identity == temp_id and final.data == proposed
                    and final.mode == original.mode and final.acl == original.acl
                    and previous == original and leftover is None):
                _discard(k, a, parents, backup, previous)
                return final
            if final == original and previous is None and (leftover is None or leftover == staging):
                if leftover is not None:
                    _discard(k, a, parents, temp, staging)
                attempted = False
                raise ProtectedFileError(tr('Файл не изменён: Windows отклонила замену. Черновик остался в окне.')) from error
            raise OSError("Uncertain ReplaceFile outcome") from error
        except (OSError, ProtectedFileError) as error:
            if attempted:
                raise ProtectedFileError(
                    tr('Исход замены не подтверждён. Не повторяйте запись: сравните {0}, {1} и {2}, если они существуют. Черновик доступен для копирования.', path.name, backup.name, temp.name)
                ) from error
            if isinstance(error, ProtectedFileError):
                raise
            raise ProtectedFileError(tr('Не удалось подготовить запись. Оригинал не заменялся; черновик сохранён в окне.')) from error
        finally:
            if temp_id is not None and not attempted:
                try:
                    leftover = _maybe(k, a, parents, temp)
                    if (leftover and leftover.identity == temp_id
                            and (leftover.data == b"" or leftover.data == proposed)):
                        _discard(k, a, parents, temp, leftover)
                except (OSError, ProtectedFileError):
                    pass


def optional_file(path, *, limit):
    """Distinguish a missing leaf from a missing/redirected parent."""
    with _pinned(path) as (k, a, parents):
        try:
            proof = _read(k, a, parents, path, limit=limit)
        except FileNotFoundError:
            proof = None
        return parents, proof


class _RenameInfo(ctypes.Structure):
    _fields_ = [("replace", ctypes.c_ubyte), ("root", w.HANDLE),
                ("length", w.DWORD), ("name", w.WCHAR * 1)]


def _publish(k, handle, target):
    """FileRenameInfo, ReplaceIfExists=FALSE; rename this held file only."""
    name = str(target).encode("utf-16-le")
    length = max(ctypes.sizeof(_RenameInfo), _RenameInfo.name.offset + len(name) + 2)
    buf = ctypes.create_string_buffer(length)
    info = _RenameInfo.from_buffer(buf)
    info.length = len(name)
    ctypes.memmove(ctypes.addressof(buf) + _RenameInfo.name.offset, name, len(name))
    _ok(k.SetFileInformationByHandle(handle, 3, buf, length))


def create_file(path, expected_parents, proposed, validate):
    """Publish a complete file exclusively. A concurrent creator always wins."""
    with _pinned(path) as (k, a, parents):
        def absent():
            if parents != expected_parents:
                raise ProtectedFileError(tr('Файл изменился на диске: родительский каталог сменился.'))
            try:
                path.lstat()  # A competing leaf, even a link, need never be opened.
            except FileNotFoundError:
                return
            raise ProtectedFileError(tr('Файл изменился на диске: имя уже занято.'))
        absent()
        temp = path.with_name(f".gv-{uuid.uuid4().hex}.tmp")
        key = None
        published = False
        try:
            with _handle(k, temp, create=True) as (h, _, key):
                count = w.DWORD()
                _ok(k.WriteFile(h, proposed, len(proposed), ctypes.byref(count), None))
                _ok(k.FlushFileBuffers(h))
                if count.value != len(proposed):
                    raise ProtectedFileError(tr('Не все байты записаны во временный файл.'))
            with _handle(k, temp, deleting=True) as held:
                proof = _proof(k, a, parents, *held)
                if proof.identity != key or proof.data != proposed or proof.mode != (0,):
                    raise ProtectedFileError(tr('Временная копия изменилась.'))
                validate()
                absent()
                _publish(k, held[0], path)
                published = True
                if _read(k, a, parents, path) != proof:
                    raise ProtectedFileError(tr('Создание не подтверждено. Проверьте файл перед повторной записью.'))
                return proof
        except FileExistsError as error:
            raise ProtectedFileError(tr('Файл изменился на диске: другой процесс уже создал его.')) from error
        finally:
            if key is not None and not published:
                try:
                    item = _maybe(k, a, parents, temp)
                    if item and item.identity == key and item.data in (b"", proposed):
                        _discard(k, a, parents, temp, item)
                except (OSError, ProtectedFileError):
                    pass


@dataclass(frozen=True, kw_only=True)
class StreamProof:
    parents: tuple
    identity: tuple
    mode: tuple
    acl: bytes
    size: int
    sha256: str


def _header(k, a, h, info, identity):
    # Include write time, attributes, owner/group/DACL and link count; a
    # concurrent editor may preserve length, but cannot preserve the digest.
    return (identity, (info.size_hi << 32) + info.size_lo,
            (info.attrs & ~(0x20 | 0x80),), _dacl(k, a, h), info.links,
            info.modified.dwHighDateTime, info.modified.dwLowDateTime)


def _stream(k, a, parents, h, info, identity, *, limit, check, sink=None):
    before = _header(k, a, h, info, identity)
    if before[1] > limit:
        raise ProtectedFileError(tr('Файл превышает лимит потоковой проверки.'))
    if before[4] != 1 or before[2][0] & (_DIR | _REPARSE):
        raise ProtectedFileError(tr('Неподдерживаемый тип исходного файла.'))
    block = ctypes.create_string_buffer(1024 * 1024)
    digest, size = hashlib.sha256(), 0
    count, written = w.DWORD(), w.DWORD()
    while True:
        check()
        _ok(k.ReadFile(h, block, len(block), ctypes.byref(count), None))
        if not count.value:
            break
        size += count.value
        if size > limit or size > before[1]:
            raise ProtectedFileError(tr('Размер увеличился во время потокового чтения.'))
        digest.update(block[:count.value])
        if sink is not None:
            _ok(k.WriteFile(sink, block, count.value, ctypes.byref(written), None))
            if written.value != count.value:
                raise ProtectedFileError(tr('Неполная потоковая запись.'))
    if size != before[1] or _header(k, a, h, *_info(k, h)) != before:
        raise ProtectedFileError(tr('Файл изменился во время потоковой проверки.'))
    return StreamProof(parents=parents, identity=identity, mode=before[2], acl=before[3],
                       size=size, sha256=digest.hexdigest())


def stream_file(path, *, limit, check):
    with _pinned(path) as (k, a, parents):
        with _handle(k, path, stable=True) as opened:
            return _stream(k, a, parents, *opened, limit=limit, check=check)


def stream_header(path):
    """Cheap physical evidence, no payload bytes read."""
    with _pinned(path) as (k, a, parents):
        with _handle(k, path, stable=True) as opened:
            return parents, _header(k, a, *opened)


def replace_from_stream(path, original, source, source_header, *, size, digest, limit, check, validate, authorize):
    """Bounded same-directory staging and the existing Win32 replace contract.

    Hold the source open without sharing WRITE/DELETE until reconciliation.
    Never copy from a pathname re-opened after verification. A failure before
    ReplaceFileW leaves the original and the cache untouched.
    """
    if not 0 <= size <= limit:
        raise ProtectedFileError(tr('Размер превышает лимит локального восстановления.'))
    with _pinned(path) as (k, a, parents), _pinned(source) as (_, _, source_parents):
        def fresh():
            if _read(k, a, parents, path) != original:
                raise ProtectedFileError(tr('Файл изменился на диске.'))
        fresh()
        if original.mode[0] & ~(0x2 | 0x4 | 0x2000):
            raise ProtectedFileError(tr('Особый режим либо только чтение; запись запрещена.'))
        token = uuid.uuid4().hex
        temp, backup = (path.with_name(f".gv-{token}.{suffix}") for suffix in ("tmp", "bak"))
        temp_id, attempted = None, False

        def inspect(k, a, parents, *opened):
            return _stream(k, a, parents, *opened, limit=limit, check=check)

        def sample(target):
            with _handle(k, target, stable=True) as opened:
                return inspect(k, a, parents, *opened)

        def absent(target):
            try:
                target.lstat()
            except FileNotFoundError:
                return True
            return False

        def cleanup_own(proof):
            # Reconciliation/cleanup after a timeout still needs to release
            # this verified handle. Do not stream again if a deadline expired.
            if proof is not None:
                _discard(k, a, parents, temp, proof, inspect=inspect)

        with _handle(k, source, stable=True) as source_opened:
            initial = _header(k, a, *source_opened)
            if (source_parents, initial) != source_header or initial[1] != size:
                raise ProtectedFileError(tr('Локальный payload или его каталог изменился.'))
            staged = None
            try:
                with _handle(k, temp, create_acl=original.acl, deleting=True) as (handle, _, temp_id):
                    try:
                        if _dacl(k, a, handle) != original.acl:
                            raise ProtectedFileError(tr('Не удалось сохранить ACL временного файла.'))
                        copied = _stream(k, a, source_parents, *source_opened,
                                         limit=size, check=check, sink=handle)
                        if copied.size != size or copied.sha256 != digest:
                            raise ProtectedFileError(tr('SHA-256 или размер локального payload не совпадает с pointer.'))
                        _ok(k.FlushFileBuffers(handle))
                        if original.mode[0]:
                            mode = _BasicInfo(attrs=original.mode[0] | 0x20)
                            _ok(k.SetFileInformationByHandle(handle, 0, ctypes.byref(mode), ctypes.sizeof(mode)))
                        _ok(k.SetFilePointerEx(handle, 0, None, 0))
                        staged = inspect(k, a, parents, handle, *_info(k, handle))
                        if (staged.identity != temp_id or staged.mode != original.mode or staged.acl != original.acl
                                or staged.size != size or staged.sha256 != digest or not absent(backup)):
                            raise ProtectedFileError(tr('Не доказана временная копия payload.'))
                        validate()
                        check()
                        if _header(k, a, source_opened[0], *_info(k, source_opened[0])) != initial:
                            raise ProtectedFileError(tr('Локальный payload изменился.'))
                        fresh()
                        check()
                        authorize()
                        fresh()
                        check()
                        if not absent(backup):
                            raise ProtectedFileError(tr('Имя backup занято.'))
                    except Exception:
                        # Still exclusively held CREATE_NEW handle: no external
                        # writer could replace or edit the temporary file.
                        disposition = ctypes.c_ubyte(1)
                        _ok(k.SetFileInformationByHandle(handle, 4, ctypes.byref(disposition), 1))
                        raise
                attempted = True
                try:
                    _replace(k, path, temp, backup)
                    error = None
                except OSError as exc:
                    error = exc
                final = sample(path)
                previous = _maybe(k, a, parents, backup)
                if (final == staged and previous == original and absent(temp)):
                    _discard(k, a, parents, backup, previous)
                    return final
                if (final.identity == original.identity and final.size == len(original.data)
                        and final.sha256 == hashlib.sha256(original.data).hexdigest()
                        and final.acl == original.acl and final.mode == original.mode
                        and previous is None and (absent(temp) or sample(temp) == staged)):
                    if not absent(temp):
                        cleanup_own(staged)
                    attempted = False
                    raise ProtectedFileError(tr('Windows отклонила замену. Исходный pointer сохранён.')) from error
                raise OSError("Uncertain ReplaceFile outcome") from error
            except (OSError, ValueError) as err:
                if attempted:
                    raise ProtectedFileError(
                        tr('Исход публикации не подтверждён. Не повторяйте: сравните {0}, {1} и {2}, если они существуют.', path.name, backup.name, temp.name)) from err
                raise
            finally:
                # After the CREATE_NEW handle closes, delete only a verified
                # complete staging file. A competing edit must be retained.
                if staged is not None and not attempted:
                    try:
                        cleanup_own(staged)
                    except (OSError, ProtectedFileError):
                        pass
