"""Run a program together with every process it starts, as one unit.

FreeFileSync.exe is a small launcher; the program that synchronizes is a separate
executable in Bin. Stopping only the launched process would leave that one writing.
"""
from __future__ import annotations

import os
import signal
import subprocess
import time

STOP_TIMEOUT = 10


class TreeTimeout(subprocess.TimeoutExpired):
    """The run timed out; tree_stopped tells whether every process is known to have ended."""
    def __init__(self, cmd, timeout, tree_stopped: bool):
        super().__init__(cmd, timeout)
        self.tree_stopped = tree_stopped


class _PosixTree:
    """A new session; a descendant that starts its own session is not covered."""
    def __init__(self, args, **kwargs):
        self.proc = subprocess.Popen(args, start_new_session=True, **kwargs)

    def _signal(self, number: int) -> bool:
        try:
            os.killpg(self.proc.pid, number)
            return True
        except (ProcessLookupError, PermissionError):  # macOS: EPERM when only zombies remain.
            return False

    def active(self) -> bool:
        return self.proc.poll() is None or self._signal(0)

    def terminate(self) -> None:
        self._signal(signal.SIGKILL)

    def close(self) -> None:
        pass


class _WindowsTree:
    """A job object. The process starts suspended so that no child can precede the assignment."""
    CREATE_SUSPENDED = 0x4
    BASIC_ACCOUNTING = 1

    def __init__(self, args, **kwargs):
        import ctypes
        from ctypes import wintypes

        class Accounting(ctypes.Structure):
            _fields_ = [("times", ctypes.c_int64*4)] + [(name, wintypes.DWORD) for name in (
                "page_faults", "total_processes", "active_processes", "terminated_processes")]

        self._ctypes, self._accounting = ctypes, Accounting
        k = self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k.CreateJobObjectW.argtypes = [wintypes.LPVOID, wintypes.LPCWSTR]
        k.CreateJobObjectW.restype = wintypes.HANDLE
        k.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]
        k.TerminateJobObject.argtypes = [wintypes.HANDLE, wintypes.UINT]
        k.QueryInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, wintypes.LPVOID,
                                                wintypes.DWORD, wintypes.LPVOID]
        k.CloseHandle.argtypes = [wintypes.HANDLE]
        resume = ctypes.WinDLL("ntdll").NtResumeProcess
        resume.argtypes, resume.restype = [wintypes.HANDLE], ctypes.c_long

        self._job = k.CreateJobObjectW(None, None)
        if not self._job:
            raise ctypes.WinError(ctypes.get_last_error())
        try:
            self.proc = subprocess.Popen(args, creationflags=self.CREATE_SUSPENDED, **kwargs)
            try:
                handle = int(self.proc._handle)
                if not k.AssignProcessToJobObject(self._job, handle):
                    raise ctypes.WinError(ctypes.get_last_error())
                if resume(handle) < 0:
                    raise OSError("Could not resume the launched process.")
            except BaseException:
                self.proc.kill()  # It never ran, so it has no children.
                self.proc.wait()
                raise
        except BaseException:
            self.close()
            raise

    def active(self) -> bool:
        info = self._accounting()
        if not self._kernel32.QueryInformationJobObject(self._job, self.BASIC_ACCOUNTING, self._ctypes.byref(info),
                                                        self._ctypes.sizeof(info), None):
            raise self._ctypes.WinError(self._ctypes.get_last_error())
        return info.active_processes > 0

    def terminate(self) -> None:
        self._kernel32.TerminateJobObject(self._job, 1)

    def close(self) -> None:
        self._kernel32.CloseHandle(self._job)


def _wait_inactive(tree, deadline: float) -> bool:
    while tree.active():
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _stop(tree) -> bool:
    try:
        tree.terminate()
        tree.proc.wait(STOP_TIMEOUT)
        return _wait_inactive(tree, time.monotonic()+STOP_TIMEOUT)
    except (OSError, subprocess.TimeoutExpired):
        return False


def run_tree(args: list[str], *, timeout: float, stdin, stdout, stderr) -> subprocess.CompletedProcess:
    """Like subprocess.run without a shell, but the run lasts until the whole tree has ended.

    On timeout, or any other interruption, the whole tree is stopped before this returns.
    """
    deadline = time.monotonic()+timeout
    tree = (_WindowsTree if os.name == "nt" else _PosixTree)(
        args, shell=False, stdin=stdin, stdout=stdout, stderr=stderr)
    try:
        try:
            code = tree.proc.wait(timeout)
            finished = _wait_inactive(tree, deadline)
        except subprocess.TimeoutExpired:
            finished = False
        except BaseException:
            _stop(tree)
            raise
        if not finished:
            raise TreeTimeout(args, timeout, _stop(tree))
        return subprocess.CompletedProcess(args, code)
    finally:
        tree.close()
