"""Latch the emergency stop and cancel registered incident work (R7, R9)."""

import asyncio
import os
import signal
import subprocess
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager, suppress
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from firstresponder.trace import TraceWriter

_CONTROL_RUN_ID = "kill-switch"


def process_group_options() -> dict[str, int | bool]:
    """Isolate a subprocess tree when launching a tracked command (R7.1)."""
    if os.name == "nt":
        return {"creationflags": subprocess.CREATE_NEW_PROCESS_GROUP}
    return {"start_new_session": True}


def write_kill_flag(path: Path) -> None:
    """Create the local stop flag without storing any credentials (R7.1)."""
    path.parent.mkdir(parents=True, exist_ok=True)
    path.touch(exist_ok=True)


def _windows_tree_pids(root: int) -> set[int]:
    """Snapshot descendants before taskkill removes their parent links (R7.1)."""
    import ctypes
    from ctypes import wintypes

    class ProcessEntry(ctypes.Structure):
        _fields_ = [
            ("size", wintypes.DWORD),
            ("usage", wintypes.DWORD),
            ("pid", wintypes.DWORD),
            ("heap", ctypes.c_size_t),
            ("module", wintypes.DWORD),
            ("threads", wintypes.DWORD),
            ("parent", wintypes.DWORD),
            ("priority", wintypes.LONG),
            ("flags", wintypes.DWORD),
            ("name", wintypes.WCHAR * 260),
        ]

    kernel = ctypes.WinDLL("kernel32", use_last_error=True)
    snapshot = kernel.CreateToolhelp32Snapshot
    snapshot.argtypes = (wintypes.DWORD, wintypes.DWORD)
    snapshot.restype = wintypes.HANDLE
    first = kernel.Process32FirstW
    next_entry = kernel.Process32NextW
    for function in (first, next_entry):
        function.argtypes = (wintypes.HANDLE, ctypes.POINTER(ProcessEntry))
        function.restype = wintypes.BOOL
    kernel.CloseHandle.argtypes = (wintypes.HANDLE,)
    handle = snapshot(2, 0)  # TH32CS_SNAPPROCESS
    if handle == ctypes.c_void_p(-1).value:
        raise ctypes.WinError(ctypes.get_last_error())

    children: dict[int, set[int]] = {}
    try:
        entry = ProcessEntry(size=ctypes.sizeof(ProcessEntry))
        if not first(handle, ctypes.byref(entry)):
            raise ctypes.WinError(ctypes.get_last_error())
        while True:
            children.setdefault(entry.parent, set()).add(entry.pid)
            if not next_entry(handle, ctypes.byref(entry)):
                if (error := ctypes.get_last_error()) != 18:  # ERROR_NO_MORE_FILES
                    raise ctypes.WinError(error)
                break
    finally:
        kernel.CloseHandle(handle)

    tree = {root}
    pending = [root]
    while pending:
        descendants = children.get(pending.pop(), set()) - tree
        tree.update(descendants)
        pending.extend(descendants)
    return tree


async def _kill_windows_tree(pid: int) -> None:
    """Use taskkill and wait on handles for the root and its descendants (R7.1)."""
    import _winapi

    handles = []
    try:
        for member in _windows_tree_pids(pid):
            try:
                handles.append(_winapi.OpenProcess(0x100000, False, member))
            except OSError as exc:
                if exc.winerror != 87:  # ERROR_INVALID_PARAMETER, process exited
                    raise
        taskkill = await asyncio.create_subprocess_exec(
            "taskkill.exe",
            "/PID",
            str(pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await taskkill.wait()
        finally:
            if taskkill.returncode is None:
                taskkill.kill()
                await taskkill.wait()
        while any(
            _winapi.WaitForSingleObject(handle, 0) != _winapi.WAIT_OBJECT_0
            for handle in handles
        ):
            await asyncio.sleep(0.01)
    finally:
        for handle in handles:
            _winapi.CloseHandle(handle)


async def _kill_posix_tree(pid: int) -> None:
    """Kill a dedicated group and confirm no live group members remain (R7.1)."""
    if os.getpgrp() == pid:
        raise RuntimeError("Tracked command must have its own process group")
    with suppress(ProcessLookupError):
        os.killpg(pid, signal.SIGKILL)
    while True:
        probe = await asyncio.create_subprocess_exec(
            "ps",
            "-axo",
            "pgid=,stat=",
            stdout=asyncio.subprocess.PIPE,
        )
        try:
            output, _ = await probe.communicate()
        finally:
            if probe.returncode is None:
                probe.kill()
                await probe.wait()
        if probe.returncode != 0:
            raise RuntimeError("Could not verify process group exit")
        if not any(
            group == str(pid).encode() and not state.startswith(b"Z")
            for group, state in (line.split() for line in output.splitlines())
        ):
            return
        await asyncio.sleep(0.01)


async def _kill_process(proc: asyncio.subprocess.Process) -> None:
    if os.name == "nt":
        await _kill_windows_tree(proc.pid)
    else:
        await _kill_posix_tree(proc.pid)
    await proc.wait()


class KillSwitch:
    """Coordinate the local flag, active tasks and command trees (R7)."""

    def __init__(
        self,
        trace: TraceWriter,
        flag_path: Path,
        poll_interval_s: float = 0.2,
    ) -> None:
        self._trace = trace
        self._flag_path = flag_path
        self._poll_interval = poll_interval_s
        self._since: datetime | None = None
        self._operation: asyncio.Task[None] | None = None
        self._watcher: asyncio.Task[None] | None = None
        self._runs: dict[
            asyncio.Task[Any], tuple[str, Callable[[], str | None] | None]
        ] = {}
        self._killed: set[str] = set()
        self._processes: set[asyncio.subprocess.Process] = set()
        self.is_engaged()

    def is_engaged(self) -> bool:
        """Latch a flag observed by any admission or status check (R7.2)."""
        if self._since is None and self._flag_path.exists():
            self._since = datetime.now(UTC)
        return self._since is not None

    @property
    def since(self) -> datetime | None:
        self.is_engaged()
        return self._since

    def accepting_runs(self) -> bool:
        return not self.is_engaged()

    def was_killed(self, run_id: str) -> bool:
        """Let the run owner recognize kill-switch cancellation (R7.1)."""
        return run_id in self._killed

    @asynccontextmanager
    async def guard(
        self,
        run_id: str,
        state_getter: Callable[[], str | None] | None = None,
    ) -> AsyncIterator[None]:
        """Register the owning task and propagate cancellation (R7.1)."""
        if self.is_engaged():
            self._killed.add(run_id)
            raise asyncio.CancelledError
        task = asyncio.current_task()
        assert task is not None
        previous = self._runs.get(task)
        self._runs[task] = (run_id, state_getter)
        try:
            yield
        finally:
            if previous is None:
                self._runs.pop(task)
            else:
                self._runs[task] = previous

    def track_process(self, proc: asyncio.subprocess.Process) -> None:
        """Register a command launched with process_group_options (R7.1)."""
        self._processes.add(proc)
        if self.is_engaged() and self._operation is not None and self._operation.done():
            self._operation = asyncio.create_task(self._stop_remaining())

    def untrack_process(self, proc: asyncio.subprocess.Process) -> None:
        """Release a command once its owner has confirmed its tree exited (R7.1)."""
        self._processes.discard(proc)

    async def trigger(self, source: str, reason: str | None = None) -> None:
        """Latch once and finish the shutdown even if the caller disconnects (R7.1)."""
        if self._operation is None:
            self._since = self._since or datetime.now(UTC)
            runs: dict[str, str | None] = {}
            cancelled = []
            for task, (run_id, get_state) in tuple(self._runs.items()):
                if task.done():
                    continue
                state = None
                if get_state is not None:
                    with suppress(Exception):
                        state = get_state()
                if state is not None or run_id not in runs:
                    runs[run_id] = state
                self._killed.add(run_id)
                task.cancel()
                cancelled.append(task)
            self._operation = asyncio.create_task(
                self._finish_kill(source, reason, runs, cancelled)
            )
        await asyncio.shield(self._operation)

    async def _stop_remaining(
        self, tasks: list[asyncio.Task[Any]] | None = None
    ) -> None:
        async with asyncio.timeout(1.65):
            while self._processes:
                processes = tuple(self._processes)
                results = await asyncio.gather(
                    *(_kill_process(proc) for proc in processes),
                    return_exceptions=True,
                )
                for proc, result in zip(processes, results, strict=True):
                    if not isinstance(result, BaseException):
                        self._processes.discard(proc)
                for result in results:
                    if isinstance(result, BaseException):
                        raise result
            if tasks:
                await asyncio.wait(tasks)

    async def _finish_kill(
        self,
        source: str,
        reason: str | None,
        runs: dict[str, str | None],
        tasks: list[asyncio.Task[Any]],
    ) -> None:
        results = await asyncio.gather(
            asyncio.to_thread(write_kill_flag, self._flag_path),
            asyncio.to_thread(
                self._trace.write,
                _CONTROL_RUN_ID,
                "killed",
                status="killed",
                reason=reason,
                args={
                    "source": source,
                    "runs": [
                        {"run_id": run_id, "state": state}
                        for run_id, state in runs.items()
                    ],
                },
            ),
            self._stop_remaining(tasks),
            return_exceptions=True,
        )
        for result in results:
            if isinstance(result, BaseException):
                raise result
        if self._processes:
            await self._stop_remaining()

    def reset(self, source: str) -> None:
        """Clear the latch only through an explicit operator reset (R7.3)."""
        if self._operation is not None and not self._operation.done():
            raise RuntimeError("Kill in progress")
        if self._processes and self.is_engaged():
            raise RuntimeError("Process exit has not been confirmed")
        if self.is_engaged() and any(task.cancelling() for task in self._runs):
            raise RuntimeError("Run cancellation has not been confirmed")
        self._trace.write(_CONTROL_RUN_ID, "kill_reset", args={"source": source})
        self._flag_path.unlink(missing_ok=True)
        self._since = None
        self._operation = None

    async def start_watcher(self) -> None:
        """Start the local flag poller (R7.1)."""
        if self._watcher is None:
            self._watcher = asyncio.create_task(self._watch())

    async def stop_watcher(self) -> None:
        """Stop polling and wait for any shutdown already in progress (R7.1)."""
        if self._watcher is not None:
            self._watcher.cancel()
            await asyncio.gather(self._watcher, return_exceptions=True)
            self._watcher = None
        if self._operation is not None:
            await asyncio.gather(self._operation, return_exceptions=True)

    async def _watch(self) -> None:
        while True:
            if self.is_engaged() and self._operation is None:
                # Retain a failed operation so the API reports failure and we never relatch.
                await asyncio.gather(self.trigger("flag_file"), return_exceptions=True)
            await asyncio.sleep(self._poll_interval)
