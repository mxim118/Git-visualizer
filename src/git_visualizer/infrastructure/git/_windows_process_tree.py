"""Управление Win32 Job Object и возобновление Git после назначения в Job."""

import ctypes
from ctypes import wintypes

CREATE_SUSPENDED = 0x00000004
_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
_JOB_OBJECT_EXTENDED_LIMIT_INFORMATION = 9
_PROCESS_SET_QUOTA = 0x0100
_PROCESS_TERMINATE = 0x0001
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TH32CS_SNAPTHREAD = 0x00000004
_THREAD_SUSPEND_RESUME = 0x0002
_INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value
_DWORD_ERROR = wintypes.DWORD(-1).value
_ERROR_NO_MORE_FILES = 18


class _BasicLimitInformation(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", wintypes.DWORD),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", wintypes.DWORD),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", wintypes.DWORD),
        ("SchedulingClass", wintypes.DWORD),
    ]


class _IoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _ExtendedLimitInformation(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _BasicLimitInformation),
        ("IoInfo", _IoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


class _ThreadEntry(ctypes.Structure):
    _fields_ = [
        ("dwSize", wintypes.DWORD),
        ("cntUsage", wintypes.DWORD),
        ("th32ThreadID", wintypes.DWORD),
        ("th32OwnerProcessID", wintypes.DWORD),
        ("tpBasePri", wintypes.LONG),
        ("tpDeltaPri", wintypes.LONG),
        ("dwFlags", wintypes.DWORD),
    ]


_kernel = ctypes.WinDLL("kernel32", use_last_error=True)


def _bind(name, result, *arguments):
    function = getattr(_kernel, name)
    function.restype = result
    function.argtypes = arguments
    return function


_create_job = _bind("CreateJobObjectW", wintypes.HANDLE, ctypes.c_void_p, wintypes.LPCWSTR)
_set_job_information = _bind(
    "SetInformationJobObject",
    wintypes.BOOL,
    wintypes.HANDLE,
    ctypes.c_int,
    ctypes.c_void_p,
    wintypes.DWORD,
)
_open_process = _bind("OpenProcess", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_assign_job = _bind("AssignProcessToJobObject", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE)
_is_process_in_job = _bind("IsProcessInJob", wintypes.BOOL, wintypes.HANDLE, wintypes.HANDLE, ctypes.POINTER(wintypes.BOOL))
_close_handle = _bind("CloseHandle", wintypes.BOOL, wintypes.HANDLE)
_snapshot_threads = _bind("CreateToolhelp32Snapshot", wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD)
_first_thread = _bind("Thread32First", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
_next_thread = _bind("Thread32Next", wintypes.BOOL, wintypes.HANDLE, ctypes.POINTER(_ThreadEntry))
_open_thread = _bind("OpenThread", wintypes.HANDLE, wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
_resume_thread = _bind("ResumeThread", wintypes.DWORD, wintypes.HANDLE)


class WindowsJob:
    """Единственный, ненаследуемый handle Job с завершением дерева при закрытии."""

    def __init__(self) -> None:
        handle = _create_job(None, None)
        if not handle:
            raise ctypes.WinError(ctypes.get_last_error())
        self._handle = handle
        try:
            self._set_limits(_JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE)
        except OSError:
            self.close()
            raise

    def _set_limits(self, flags: int) -> None:
        limits = _ExtendedLimitInformation()
        limits.BasicLimitInformation.LimitFlags = flags
        if not _set_job_information(
            self._handle,
            _JOB_OBJECT_EXTENDED_LIMIT_INFORMATION,
            ctypes.byref(limits),
            ctypes.sizeof(limits),
        ):
            raise ctypes.WinError(ctypes.get_last_error())

    def allow_remaining_processes(self) -> None:
        """После успеха оставляет штатные отсоединённые процессы работать."""
        self._set_limits(0)

    def assign_handle(self, process) -> None:
        """Assign and verify the exact owned suspended process, before resume."""
        if not _assign_job(self._handle, process):
            raise ctypes.WinError(ctypes.get_last_error())
        member = wintypes.BOOL()
        if not _is_process_in_job(process, self._handle, ctypes.byref(member)):
            raise ctypes.WinError(ctypes.get_last_error())
        if not member.value:
            raise OSError("Git process containment could not be verified")

    def assign(self, pid: int) -> None:
        process = _open_process(
            _PROCESS_TERMINATE | _PROCESS_SET_QUOTA | _PROCESS_QUERY_LIMITED_INFORMATION, False, pid
        )
        if not process:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            self.assign_handle(process)
        finally:
            _close_handle(process)

    def close(self) -> None:
        if self._handle is not None:
            _close_handle(self._handle)
            self._handle = None


def resume_primary_thread(thread) -> None:
    previous = _resume_thread(thread)
    if previous == _DWORD_ERROR:
        raise ctypes.WinError(ctypes.get_last_error())
    if previous != 1:
        raise OSError("Unexpected suspend count for the owned Git process")


def resume_suspended_process(pid: int) -> None:
    """Возобновляет главный поток, handle которого subprocess уже закрыл."""
    snapshot = _snapshot_threads(_TH32CS_SNAPTHREAD, 0)
    if snapshot == _INVALID_HANDLE_VALUE:
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        entry = _ThreadEntry(dwSize=ctypes.sizeof(_ThreadEntry))
        found = _first_thread(snapshot, ctypes.byref(entry))
        while found:
            if entry.th32OwnerProcessID == pid:
                thread = _open_thread(_THREAD_SUSPEND_RESUME, False, entry.th32ThreadID)
                if not thread:
                    raise ctypes.WinError(ctypes.get_last_error())
                try:
                    resume_primary_thread(thread)
                finally:
                    _close_handle(thread)
                return
            entry.dwSize = ctypes.sizeof(_ThreadEntry)
            found = _next_thread(snapshot, ctypes.byref(entry))
        error = ctypes.get_last_error()
        if error != _ERROR_NO_MORE_FILES:
            raise ctypes.WinError(error)
        raise OSError("The suspended Git process has no primary thread")
    finally:
        _close_handle(snapshot)
