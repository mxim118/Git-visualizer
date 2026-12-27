"""Pinned, no-follow Windows I/O for worktree files (decision 119).

ReplaceFileW has documented partial failure outcomes. Never assume that a
reported failure means rollback, and never write over an unrecognised file.
"""
import ctypes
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
        raise ProtectedFileError("Безопасное сохранение доступно только в Windows.")
    k = ctypes.WinDLL("kernel32", use_last_error=True)
    a = ctypes.WinDLL("advapi32", use_last_error=True)
    k.CreateFileW.argtypes = [w.LPCWSTR, w.DWORD, w.DWORD, ctypes.POINTER(_SA), w.DWORD, w.DWORD, w.HANDLE]
    k.CreateFileW.restype = w.HANDLE
    k.CloseHandle.argtypes = [w.HANDLE]
    k.GetFileInformationByHandle.argtypes = [w.HANDLE, ctypes.POINTER(_Info)]
    k.ReadFile.argtypes = [w.HANDLE, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD), ctypes.c_void_p]
    k.WriteFile.argtypes = k.ReadFile.argtypes
    k.FlushFileBuffers.argtypes = [w.HANDLE]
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
        raise ProtectedFileError("Невозможно установить физическую идентичность файла.")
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
            raise ProtectedFileError("Невозможно проверить DACL файла.")
        raw = ctypes.string_at(sd, size)
        revision, _, flags, owner, group, _, acl = struct.unpack_from("<BBHIIII", raw)
        if revision != 1 or not flags & 0x8000 or not owner or not group:
            raise ProtectedFileError("Невозможно сопоставить дескриптор безопасности.")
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
def _handle(k, path, *, directory=False, create_acl=None, create=False, deleting=False):
    if create_acl is not None:
        sd = ctypes.create_string_buffer(create_acl)
        sa = _SA(ctypes.sizeof(_SA), ctypes.addressof(sd), False)
    access = 0 if directory else _READ | _READ_CONTROL
    # Ancestors stay open without FILE_SHARE_DELETE across the operation.
    share = 3 if directory else 7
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
            raise ProtectedFileError("Ссылка, junction/reparse или иной тип файла не поддерживается.")
        if not directory and info.links != 1:
            raise ProtectedFileError("Редактор не изменяет файл с несколькими жёсткими ссылками.")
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
        raise ProtectedFileError("Неподдерживаемый или неоднозначный путь Windows.")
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
        raise ProtectedFileError(f"Файл превышает лимит {limit // 1024} КиБ.")
    buf, count = ctypes.create_string_buffer(size + 1), w.DWORD()
    _ok(k.ReadFile(h, buf, size + 1, ctypes.byref(count), None))
    if count.value != size:
        raise ProtectedFileError("Размер файла изменился во время чтения.")
    return FileProof(parents=parents, identity=key, mode=(info.attrs & ~(0x20 | 0x80),),
                     acl=_dacl(k, a, h), data=bytes(buf[:size]))


def _read(k, a, parents, path, *, limit=BYTE_LIMIT):
    with _handle(k, path) as opened:
        return _proof(k, a, parents, *opened, limit=limit)


def _discard(k, a, parents, path, expected):
    # Do not unlink by name after a separate check: delete this verified
    # handle, with third-party writes/renames held off until it is closed.
    with _handle(k, path, deleting=True) as opened:
        if _proof(k, a, parents, *opened) != expected:
            raise ProtectedFileError("Временная копия изменилась.")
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
                raise ProtectedFileError("Рабочий файл изменился во время чтения.")
    except FileNotFoundError as e:
        raise ProtectedFileError("Рабочий файл или его каталог отсутствует; редактор их не создаёт.") from e


def read_file(path):
    try:
        with _pinned(path) as (k, a, parents):
            return _read(k, a, parents, path)
    except FileNotFoundError as e:
        raise ProtectedFileError("Рабочий файл или его каталог отсутствует; редактор их не создаёт.") from e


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
                raise ProtectedFileError("Файл изменился на диске. Каталог, содержимое, режим или DACL изменились.")

        fresh()
        if original.data == proposed:
            validate()
            fresh()
            return original
        if original.mode[0] & ~(0x1 | 0x2 | 0x4 | 0x2000):
            raise ProtectedFileError("Особый режим рабочего файла не поддерживается.")
        if original.mode[0] & 1:
            raise ProtectedFileError("Файл помечен «только для чтения».")
        token = uuid.uuid4().hex
        temp, backup = (path.with_name(f".gv-{token}.{suffix}") for suffix in ("tmp", "bak"))
        temp_id = None
        attempted = False
        try:
            with _handle(k, temp, create_acl=original.acl) as (h, _, key):
                temp_id = key
                if _dacl(k, a, h) != original.acl:
                    raise ProtectedFileError("Нельзя создать временный файл с теми же правами доступа.")
                count = w.DWORD()
                _ok(k.WriteFile(h, proposed, len(proposed), ctypes.byref(count), None))
                _ok(k.FlushFileBuffers(h))
                if count.value != len(proposed):
                    raise ProtectedFileError("Временная копия записана не полностью.")
                if original.mode[0]:
                    mode = _BasicInfo(attrs=original.mode[0] | 0x20)
                    _ok(k.SetFileInformationByHandle(h, 0, ctypes.byref(mode), ctypes.sizeof(mode)))
            staging = _read(k, a, parents, temp)
            if staging.identity != temp_id or staging.data != proposed or _maybe(k, a, parents, backup) is not None:
                raise ProtectedFileError("Временные имена больше не принадлежат этой операции.")
            validate()  # Git operation, repo, index, available objects and active session
            if _read(k, a, parents, temp) != staging or _maybe(k, a, parents, backup) is not None:
                raise ProtectedFileError("Временные файлы изменились перед заменой.")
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
                raise ProtectedFileError("Файл не изменён: Windows отклонила замену. Черновик остался в окне.") from error
            raise OSError("Uncertain ReplaceFile outcome") from error
        except (OSError, ProtectedFileError) as error:
            if attempted:
                raise ProtectedFileError(
                    f"Исход замены не подтверждён. Не повторяйте запись: сравните {path.name}, "
                    f"{backup.name} и {temp.name}, если они существуют. Черновик доступен для копирования."
                ) from error
            if isinstance(error, ProtectedFileError):
                raise
            raise ProtectedFileError("Не удалось подготовить запись. Оригинал не заменялся; черновик сохранён в окне.") from error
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
                raise ProtectedFileError("Файл изменился на диске: родительский каталог сменился.")
            try:
                path.lstat()  # A competing leaf, even a link, need never be opened.
            except FileNotFoundError:
                return
            raise ProtectedFileError("Файл изменился на диске: имя уже занято.")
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
                    raise ProtectedFileError("Не все байты записаны во временный файл.")
            with _handle(k, temp, deleting=True) as held:
                proof = _proof(k, a, parents, *held)
                if proof.identity != key or proof.data != proposed or proof.mode != (0,):
                    raise ProtectedFileError("Временная копия изменилась.")
                validate()
                absent()
                _publish(k, held[0], path)
                published = True
                if _read(k, a, parents, path) != proof:
                    raise ProtectedFileError("Создание не подтверждено. Проверьте файл перед повторной записью.")
                return proof
        except FileExistsError as error:
            raise ProtectedFileError("Файл изменился на диске: другой процесс уже создал его.") from error
        finally:
            if key is not None and not published:
                try:
                    item = _maybe(k, a, parents, temp)
                    if item and item.identity == key and item.data in (b"", proposed):
                        _discard(k, a, parents, temp, item)
                except (OSError, ProtectedFileError):
                    pass
