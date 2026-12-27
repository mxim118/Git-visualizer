"""Private, bounded durable evidence for owned Git operations.

No receipt is trusted merely because a Git operation directory exists. A helper
only reads the app-local receipt for its own physical checkout and a one-shot nonce.
"""
import ctypes
import hashlib
import json
import os
import secrets
import stat
import tempfile
from pathlib import Path

from git_visualizer.domain.models.repository_location import RepositoryLocation
from git_visualizer.infrastructure.git.repository_location import directory_identity

MAX_RECEIPT_BYTES = 8 * 1024 * 1024
_PRIVATE_DIR = "owned-operations"


def identity(location: RepositoryLocation):
    return [{"path": str(item.path), "device": item.device, "id": item.file_id}
            for item in (location.worktree, location.git_dir, location.common_dir)]


def _check_path(path: Path, *, directory: bool = False):
    s = path.lstat()
    forbidden = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    if getattr(s, "st_file_attributes", 0) & forbidden or not (
            stat.S_ISDIR(s.st_mode) if directory else stat.S_ISREG(s.st_mode)):
        raise ValueError("Unexpected private metadata path")
    if not directory and s.st_nlink != 1:
        raise ValueError("Linked private metadata")
    return s


def _win_library():
    return ctypes.WinDLL("advapi32", use_last_error=True), ctypes.WinDLL("kernel32", use_last_error=True)


def _windows_private_directory(path, *, create=False):
    # Explicit protected owner/SYSTEM DACL, inherited by the receipt and temp.
    from ctypes import wintypes as w
    adv, kernel = _win_library()
    token = w.HANDLE()
    kernel.GetCurrentProcess.restype = w.HANDLE
    adv.OpenProcessToken.argtypes = [w.HANDLE, w.DWORD, ctypes.POINTER(w.HANDLE)]
    if not adv.OpenProcessToken(kernel.GetCurrentProcess(), 8, ctypes.byref(token)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        size = w.DWORD()
        adv.GetTokenInformation.argtypes = [w.HANDLE, ctypes.c_int, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
        adv.GetTokenInformation(token, 1, None, 0, ctypes.byref(size))
        data = ctypes.create_string_buffer(size.value)
        if not adv.GetTokenInformation(token, 1, data, size, ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        sid = ctypes.cast(data, ctypes.POINTER(ctypes.c_void_p))[0]
        sid_text = w.LPWSTR()
        adv.ConvertSidToStringSidW.argtypes = [ctypes.c_void_p, ctypes.POINTER(w.LPWSTR)]
        if not adv.ConvertSidToStringSidW(sid, ctypes.byref(sid_text)):
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            owner = sid_text.value
        finally:
            kernel.LocalFree.argtypes = [ctypes.c_void_p]
            kernel.LocalFree(sid_text)
    finally:
        kernel.CloseHandle.argtypes = [w.HANDLE]
        kernel.CloseHandle(token)

    expected_acl = "D:P(A;OICI;FA;;;" + owner + ")(A;OICI;FA;;;SY)"
    if not path.exists():
        if not create:
            raise FileNotFoundError(path)
        sd, size = ctypes.c_void_p(), w.DWORD()
        adv.ConvertStringSecurityDescriptorToSecurityDescriptorW.argtypes = [
            w.LPCWSTR, w.DWORD, ctypes.POINTER(ctypes.c_void_p), ctypes.POINTER(w.DWORD)]
        if not adv.ConvertStringSecurityDescriptorToSecurityDescriptorW(
                "O:" + owner + expected_acl, 1, ctypes.byref(sd), ctypes.byref(size)):
            raise ctypes.WinError(ctypes.get_last_error())
        class Attributes(ctypes.Structure):
            _fields_ = [("length", w.DWORD), ("descriptor", ctypes.c_void_p), ("inherit", w.BOOL)]
        try:
            attrs = Attributes(ctypes.sizeof(Attributes), sd, False)
            kernel.CreateDirectoryW.argtypes = [w.LPCWSTR, ctypes.POINTER(Attributes)]
            if not kernel.CreateDirectoryW(str(path), ctypes.byref(attrs)) and ctypes.get_last_error() != 183:
                raise ctypes.WinError(ctypes.get_last_error())
        finally:
            kernel.LocalFree(sd)
    _check_path(path, directory=True)
    # Re-open security descriptor instead of trusting a pre-existing directory.
    needed = w.DWORD()
    adv.GetFileSecurityW.argtypes = [w.LPCWSTR, w.DWORD, ctypes.c_void_p, w.DWORD, ctypes.POINTER(w.DWORD)]
    adv.GetFileSecurityW(str(path), 5, None, 0, ctypes.byref(needed))
    if not needed.value or needed.value > 65536:
        raise ValueError("Private directory permissions unavailable")
    desc = ctypes.create_string_buffer(needed.value)
    if not adv.GetFileSecurityW(str(path), 5, desc, needed, ctypes.byref(needed)):
        raise ctypes.WinError(ctypes.get_last_error())
    out, length = w.LPWSTR(), w.DWORD()
    adv.ConvertSecurityDescriptorToStringSecurityDescriptorW.argtypes = [
        ctypes.c_void_p, w.DWORD, w.DWORD, ctypes.POINTER(w.LPWSTR), ctypes.POINTER(w.DWORD)]
    if not adv.ConvertSecurityDescriptorToStringSecurityDescriptorW(
            desc, 1, 5, ctypes.byref(out), ctypes.byref(length)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        actual = out.value
        # The descriptor may order the two allowed ACEs differently.
        valid_owner = actual.startswith("O:" + owner + "D:")
        dacl = actual.partition("D:")[2]
        if not valid_owner or not dacl.startswith("P"):
            raise ValueError("Private directory ownership cannot be proven")
        aces = dacl[dacl.index("("):].replace(" ", "") if "(" in dacl else ""
        expected = {"(A;OICI;FA;;;" + owner + ")", "(A;OICI;FA;;;SY)"}
        import re
        if set(re.findall(r"\([^()]*\)", aces)) != expected or aces.count("(") != 2:
            raise ValueError("Private directory ACL does not match the owner-only contract")
    finally:
        kernel.LocalFree(out)


def _private_directory(create=False):
    base = os.environ.get("LOCALAPPDATA") if os.name == "nt" else os.environ.get("XDG_DATA_HOME")
    path = (Path(base) if base else Path.home() / ".local" / "share") / "GitVisualizer" / _PRIVATE_DIR
    if not path.exists() and not create:
        return None
    if os.name == "nt":
        if create:
            path.parent.mkdir(parents=True, exist_ok=True)
        _check_path(path.parent, directory=True)
        try:
            _windows_private_directory(path, create=create)
        except FileNotFoundError:
            if not create:
                return None
            raise
    else:
        if create:
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        info = _check_path(path, directory=True)
        if info.st_uid != os.getuid() or info.st_mode & 0o077:
            raise ValueError("Private directory is not owner-only")
    return path


def _protect(data: bytes, decrypt=False):
    # Windows DPAPI binds the envelope to the actual desktop account and
    # verifies its integrity. No secret key is stored beside the receipt.
    if os.name != "nt":
        return data  # only private POSIX-mode data, no Windows secret contract
    from ctypes import wintypes as w
    crypt = ctypes.WinDLL("crypt32", use_last_error=True)
    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    class Blob(ctypes.Structure):
        _fields_ = [("size", w.DWORD), ("data", ctypes.c_void_p)]
    raw = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(raw, ctypes.c_void_p))
    target = Blob()
    function = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    function.argtypes = [ctypes.POINTER(Blob), ctypes.c_void_p, ctypes.c_void_p,
                         ctypes.c_void_p, ctypes.c_void_p, w.DWORD, ctypes.POINTER(Blob)]
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        if target.size > MAX_RECEIPT_BYTES:
            raise ValueError("Oversized private data")
        return ctypes.string_at(target.data, target.size)
    finally:
        kernel.LocalFree.argtypes = [ctypes.c_void_p]
        kernel.LocalFree(target.data)


def _key(location):
    return hashlib.sha256(json.dumps(identity(location), sort_keys=True).encode()).hexdigest()


class Receipt:
    def __init__(self, location, *, purpose="replay"):
        if purpose not in ("replay", "bisect"):
            raise ValueError("Invalid receipt purpose")
        self.location = location
        self.purpose = purpose

    def path(self, create=False):
        root = _private_directory(create)
        suffix = ".receipt" if self.purpose == "replay" else ".bisect.receipt"
        return root / (_key(self.location) + suffix) if root else None

    def read(self):
        path = self.path()
        if path is None:
            return None
        try:
            _check_path(path)
        except FileNotFoundError:
            return None
        with path.open("rb") as f:
            encrypted = f.read(MAX_RECEIPT_BYTES + 1)
        if len(encrypted) > MAX_RECEIPT_BYTES:
            raise ValueError("Oversized receipt")
        value = json.loads(_protect(encrypted, True))
        if not isinstance(value, dict) or value.get("version") != 1 or value.get("identity") != identity(self.location):
            raise ValueError("Foreign receipt")
        return value

    def create(self, **data):
        if self.read() is not None:
            raise ValueError("An earlier owned session still requires reconciliation")
        result = dict(version=1, identity=identity(self.location), nonce=secrets.token_hex(32),
                      phase="prepared", **data)
        self.write(result, create=True)
        return result

    def write(self, data, *, create=False):
        path = self.path(True)
        if os.name != "nt" and data.get("group_messages"):
            raise ValueError("Confirmed group messages require Windows protected storage")
        encoded = _protect(json.dumps(data, sort_keys=True, ensure_ascii=False).encode())
        if len(encoded) > MAX_RECEIPT_BYTES:
            raise ValueError("Oversized receipt")
        if not create:
            _check_path(path)
        fd, temp = tempfile.mkstemp(prefix="receipt-", dir=path.parent)
        try:
            with os.fdopen(fd, "wb") as file:
                file.write(encoded)
                file.flush()
                os.fsync(file.fileno())
            if create:
                if os.name == "nt":
                    os.rename(temp, path)  # Windows refuses an existing destination.
                else:
                    os.link(temp, path)
            else:
                os.replace(temp, path)
        finally:
            Path(temp).unlink(missing_ok=True)

    def remove(self, expected):
        path = self.path()
        if path is not None and self.read() == expected:
            path.unlink()


def bisect_receipts_exist():
    """Cheap local check before resolving a repo with no native markers."""
    root = _private_directory()
    return root is not None and next(root.glob("*.bisect.receipt"), None) is not None


def reconstruct_location(entries):
    from git_visualizer.domain.models.repository_location import RepositoryLocation
    if not isinstance(entries, list) or len(entries) != 3:
        raise ValueError("Invalid physical evidence")
    dirs = [directory_identity(Path(entry["path"])) for entry in entries]
    location = RepositoryLocation(worktree=dirs[0], git_dir=dirs[1], common_dir=dirs[2])
    if identity(location) != entries:
        raise ValueError("Physical repository changed")
    return location
