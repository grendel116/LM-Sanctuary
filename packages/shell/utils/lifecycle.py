"""
lifecycle.py — Owns every child process LM-Sanctuary spawns and shuts them all down on exit.

Two layers keep exit clean:
  1. Every Popen the app creates is registered with track(). shutdown() terminates them directly.
  2. On Windows, the main process is bound to a Job Object with KILL_ON_JOB_CLOSE, so the OS
     reaps every descendant (grandchildren, shell-spawned tasks) the moment the main process ends,
     even on a crash or a Task Manager kill.
"""

import os
import sys
import atexit
import signal
import subprocess
import threading
import time

_children: set = set()
_children_lock = threading.Lock()
_shutdown_done = False
_popen_wrapped = False
_CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0x08000000)
_CREATE_NEW_CONSOLE = getattr(subprocess, "CREATE_NEW_CONSOLE", 0x00000010)


def _apply_no_window_popen_defaults(kwargs: dict) -> None:
    """Inject CREATE_NO_WINDOW and a hidden STARTUPINFO for headless Windows child processes."""
    if os.name != "nt":
        return
    flags = int(kwargs.get("creationflags") or 0)
    if (flags & _CREATE_NEW_CONSOLE) == 0:
        kwargs["creationflags"] = flags | _CREATE_NO_WINDOW
    if kwargs.get("startupinfo") is None and hasattr(subprocess, "STARTUPINFO"):
        si = subprocess.STARTUPINFO()
        si.dwFlags |= getattr(subprocess, "STARTF_USESHOWWINDOW", 1)
        si.wShowWindow = 0
        kwargs["startupinfo"] = si


def group_popen_kwargs() -> dict:
    """Popen kwargs that put a child in its own process group (POSIX) / hide its console (Windows)."""
    if os.name == "nt":
        kwargs: dict = {}
        _apply_no_window_popen_defaults(kwargs)
        return kwargs
    return {"start_new_session": True}


def _kill_windows_process_tree(root_pid: int, grace: float = 1.5) -> None:
    """Terminate `root_pid` and all descendant processes via Win32 Toolhelp32 APIs."""
    if root_pid <= 0:
        return
    try:
        import ctypes
        from ctypes import wintypes

        TH32CS_SNAPPROCESS = 0x00000002
        PROCESS_TERMINATE = 0x0001
        SYNCHRONIZE = 0x00100000

        class PROCESSENTRY32W(ctypes.Structure):
            _fields_ = [
                ("dwSize", wintypes.DWORD),
                ("cntUsage", wintypes.DWORD),
                ("th32ProcessID", wintypes.DWORD),
                ("th32DefaultHeapID", ctypes.c_size_t),
                ("th32ModuleID", wintypes.DWORD),
                ("cntThreads", wintypes.DWORD),
                ("th32ParentProcessID", wintypes.DWORD),
                ("pcPriClassBase", wintypes.LONG),
                ("dwFlags", wintypes.DWORD),
                ("szExeFile", wintypes.WCHAR * 260),
            ]

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateToolhelp32Snapshot.argtypes = [wintypes.DWORD, wintypes.DWORD]
        kernel32.CreateToolhelp32Snapshot.restype = wintypes.HANDLE
        kernel32.Process32FirstW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32FirstW.restype = wintypes.BOOL
        kernel32.Process32NextW.argtypes = [wintypes.HANDLE, ctypes.POINTER(PROCESSENTRY32W)]
        kernel32.Process32NextW.restype = wintypes.BOOL
        kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel32.OpenProcess.restype = wintypes.HANDLE
        kernel32.TerminateProcess.argtypes = [wintypes.HANDLE, wintypes.UINT]
        kernel32.TerminateProcess.restype = wintypes.BOOL
        kernel32.WaitForSingleObject.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        kernel32.WaitForSingleObject.restype = wintypes.DWORD
        kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel32.CloseHandle.restype = wintypes.BOOL

        children: dict[int, list[int]] = {}
        snap = kernel32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
        invalid_handle = ctypes.c_void_p(-1).value
        if snap and snap != invalid_handle:
            try:
                entry = PROCESSENTRY32W()
                entry.dwSize = ctypes.sizeof(PROCESSENTRY32W)
                ok = kernel32.Process32FirstW(snap, ctypes.byref(entry))
                while ok:
                    pid = int(entry.th32ProcessID)
                    ppid = int(entry.th32ParentProcessID)
                    if pid and pid != ppid:
                        children.setdefault(ppid, []).append(pid)
                    ok = kernel32.Process32NextW(snap, ctypes.byref(entry))
            finally:
                kernel32.CloseHandle(snap)

        tree_pids: list[int] = []
        seen: set[int] = set()
        queue: list[int] = [int(root_pid)]
        while queue:
            cur = queue.pop(0)
            if cur in seen or cur <= 0:
                continue
            seen.add(cur)
            tree_pids.append(cur)
            queue.extend(children.get(cur, ()))

        handles: list[int] = []
        try:
            for pid in reversed(tree_pids):
                handle = kernel32.OpenProcess(PROCESS_TERMINATE | SYNCHRONIZE, False, pid)
                if not handle:
                    handle = kernel32.OpenProcess(PROCESS_TERMINATE, False, pid)
                if handle:
                    handles.append(handle)
            for handle in handles:
                kernel32.TerminateProcess(handle, 1)
            deadline = time.monotonic() + max(0.2, grace)
            for handle in handles:
                rem_ms = max(0, int((deadline - time.monotonic()) * 1000))
                if rem_ms:
                    kernel32.WaitForSingleObject(handle, rem_ms)
        finally:
            for handle in handles:
                kernel32.CloseHandle(handle)
    except Exception:
        pass


def kill_process_tree(proc: subprocess.Popen, grace: float = 1.0) -> None:
    """Terminate a child and all its descendants; never raises."""
    if proc is None or proc.poll() is not None:
        return
    try:
        if os.name == "nt":
            _kill_windows_process_tree(int(proc.pid), grace=max(1.0, grace))
        else:
            try:
                pgid = os.getpgid(proc.pid)
            except ProcessLookupError:
                return
            os.killpg(pgid, signal.SIGTERM)
            try:
                proc.wait(timeout=grace)
                return
            except subprocess.TimeoutExpired:
                os.killpg(pgid, signal.SIGKILL)
    except Exception:
        pass
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass
    try:
        proc.wait(timeout=grace)
    except Exception:
        pass


def _suppress_headless_windows_consoles(*, force: bool = False) -> bool:
    """Ensure child processes spawned inside a windowless Windows host never flash a console."""
    global _popen_wrapped
    if sys.platform != "win32" or _popen_wrapped:
        return False
    if not force:
        try:
            import ctypes
            if ctypes.windll.kernel32.GetConsoleWindow() != 0:
                return False
        except Exception:
            return False

    orig_init = subprocess.Popen.__init__

    def _no_window_popen_init(self, *args, **kwargs):
        _apply_no_window_popen_defaults(kwargs)
        return orig_init(self, *args, **kwargs)

    subprocess.Popen.__init__ = _no_window_popen_init

    try:
        import asyncio.base_events as _abe

        orig_sub_exec = _abe.BaseEventLoop.subprocess_exec
        orig_sub_shell = _abe.BaseEventLoop.subprocess_shell

        async def _no_window_sub_exec(self, protocol_factory, *args, **kwargs):
            _apply_no_window_popen_defaults(kwargs)
            return await orig_sub_exec(self, protocol_factory, *args, **kwargs)

        async def _no_window_sub_shell(self, protocol_factory, cmd, **kwargs):
            _apply_no_window_popen_defaults(kwargs)
            return await orig_sub_shell(self, protocol_factory, cmd, **kwargs)

        _abe.BaseEventLoop.subprocess_exec = _no_window_sub_exec
        _abe.BaseEventLoop.subprocess_shell = _no_window_sub_shell
    except Exception:
        pass

    _popen_wrapped = True
    return True


def track(proc: subprocess.Popen) -> subprocess.Popen:
    """Registers a child process for termination on app exit and returns it unchanged."""
    with _children_lock:
        for finished in [p for p in _children if p.poll() is not None]:
            _children.discard(finished)
        _children.add(proc)
    return proc


def _terminate_children(grace: float = 3.0):
    with _children_lock:
        running = [p for p in _children if p.poll() is None]
        _children.clear()

    for proc in running:
        try:
            proc.terminate()
        except Exception:
            pass

    deadline = time.monotonic() + grace
    for proc in running:
        try:
            proc.wait(timeout=max(0.0, deadline - time.monotonic()))
        except Exception:
            try:
                proc.kill()
            except Exception:
                pass


def shutdown():
    """Terminates all tracked child processes. Runs once."""
    global _shutdown_done
    with _children_lock:
        if _shutdown_done:
            return
        _shutdown_done = True

    try:
        from sebile import scheduler

        scheduler.stop_scheduler()
    except Exception:
        pass

    try:
        from sebile import runner as sebile_runner

        sebile_runner.cancel_all_program_sessions()
    except Exception:
        pass

    try:
        from sebile import worktrees as sebile_worktrees

        sebile_worktrees.close_active_worktrees(allow_merge=False)
    except Exception:
        pass

    _terminate_children()


def _bind_children_to_job():
    """Binds this process to a Windows Job Object so every descendant dies with it."""
    if sys.platform != "win32":
        return
    try:
        import ctypes
        from ctypes import wintypes

        class JOBOBJECT_BASIC_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("PerProcessUserTimeLimit", wintypes.LARGE_INTEGER),
                ("PerJobUserTimeLimit", wintypes.LARGE_INTEGER),
                ("LimitFlags", wintypes.DWORD),
                ("MinimumWorkingSetSize", ctypes.c_size_t),
                ("MaximumWorkingSetSize", ctypes.c_size_t),
                ("ActiveProcessLimit", wintypes.DWORD),
                ("Affinity", ctypes.c_size_t),
                ("PriorityClass", wintypes.DWORD),
                ("SchedulingClass", wintypes.DWORD),
            ]

        class IO_COUNTERS(ctypes.Structure):
            _fields_ = [(name, ctypes.c_ulonglong) for name in (
                "ReadOperationCount", "WriteOperationCount", "OtherOperationCount",
                "ReadTransferCount", "WriteTransferCount", "OtherTransferCount",
            )]

        class JOBOBJECT_EXTENDED_LIMIT_INFORMATION(ctypes.Structure):
            _fields_ = [
                ("BasicLimitInformation", JOBOBJECT_BASIC_LIMIT_INFORMATION),
                ("IoCounters", IO_COUNTERS),
                ("ProcessMemoryLimit", ctypes.c_size_t),
                ("JobMemoryLimit", ctypes.c_size_t),
                ("PeakProcessMemoryLimit", ctypes.c_size_t),
                ("PeakJobMemoryLimit", ctypes.c_size_t),
            ]

        JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE = 0x00002000
        JobObjectExtendedLimitInformation = 9

        kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel32.CreateJobObjectW.restype = wintypes.HANDLE
        kernel32.GetCurrentProcess.restype = wintypes.HANDLE
        kernel32.SetInformationJobObject.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD]
        kernel32.AssignProcessToJobObject.argtypes = [wintypes.HANDLE, wintypes.HANDLE]

        h_job = kernel32.CreateJobObjectW(None, None)
        if not h_job:
            return

        info = JOBOBJECT_EXTENDED_LIMIT_INFORMATION()
        info.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE
        if kernel32.SetInformationJobObject(h_job, JobObjectExtendedLimitInformation, ctypes.byref(info), ctypes.sizeof(info)):
            # The handle stays open for the life of the process; the OS closes it on exit, which kills the job.
            kernel32.AssignProcessToJobObject(h_job, kernel32.GetCurrentProcess())
    except Exception as e:
        print(f"[lifecycle] Could not bind Job Object: {e}", flush=True)


def install():
    """Sets up exit handling. Call once from the main thread of the entry-point process.

    Under the Flask reloader, the parent process owns the lifecycle: its Job Object covers the
    reloading child and everything it spawns, so llama-server and ComfyUI survive code reloads
    and still die when the developer stops the app.
    """
    _suppress_headless_windows_consoles()
    if os.environ.get("WERKZEUG_RUN_MAIN") == "true":
        return
    _bind_children_to_job()
    atexit.register(shutdown)
    # Route SIGTERM through normal interpreter exit so atexit runs.
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))
