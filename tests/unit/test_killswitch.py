import asyncio
import os
import subprocess
import sys
from pathlib import Path
from time import monotonic

import pytest

from firstresponder.killswitch import KillSwitch, process_group_options
from firstresponder.trace import TraceWriter


@pytest.mark.parametrize("broken", [False, True])
def test_cancel_and_snapshot(tmp_path: Path, broken: bool) -> None:
    async def scenario() -> None:
        path = tmp_path / "trace"
        switch = KillSwitch(TraceWriter(path), tmp_path / "space dir" / "KILL")
        ready = asyncio.Event()

        def state() -> str:
            if broken:
                raise ValueError("private error")
            return "ACTING"

        async def run() -> None:
            async with switch.guard("run", state):
                ready.set()
                await asyncio.sleep(30)

        task = asyncio.create_task(run())
        await ready.wait()
        started = monotonic()
        await switch.trigger("test", "operator")
        with pytest.raises(asyncio.CancelledError):
            await task
        assert monotonic() - started < 2
        assert switch.was_killed("run")
        assert switch.is_engaged() and not switch.accepting_runs()
        await switch.trigger("repeat")
        events = TraceWriter.read(path)
        assert [event.type for event in events] == ["killed"]
        assert events[0].args == {
            "source": "test",
            "runs": [{"run_id": "run", "state": None if broken else "ACTING"}],
        }
        assert events[0].reason == "operator"

    asyncio.run(scenario())


def test_watcher_latches_and_reset_is_explicit(tmp_path: Path) -> None:
    async def scenario() -> None:
        trace_path = tmp_path / "trace"
        trace = TraceWriter(trace_path)
        flag = tmp_path / "windows path" / "KILL"
        flag.parent.mkdir()
        switch = KillSwitch(trace, flag)
        await switch.start_watcher()
        try:
            child = await asyncio.create_subprocess_exec(
                sys.executable,
                "-c",
                "from pathlib import Path; import sys; Path(sys.argv[1]).touch()",
                str(flag),
            )
            assert await asyncio.wait_for(child.wait(), 2) == 0
            async with asyncio.timeout(2):
                while not TraceWriter.read(trace_path):
                    await asyncio.sleep(0.01)
            assert KillSwitch(trace, flag).is_engaged()
            flag.unlink()
            assert switch.is_engaged()
            switch.reset("test")
            assert switch.accepting_runs()
            async with switch.guard("next"):
                pass
            assert [event.type for event in TraceWriter.read(trace_path)] == [
                "killed",
                "kill_reset",
            ]
        finally:
            await switch.stop_watcher()

    asyncio.run(scenario())


def test_normal_completion_is_not_killed(tmp_path: Path) -> None:
    async def scenario() -> None:
        switch = KillSwitch(TraceWriter(tmp_path / "trace"), tmp_path / "KILL")
        ready = asyncio.Event()

        async def complete() -> None:
            async with switch.guard("finished"):
                ready.set()

        task = asyncio.create_task(complete())
        await ready.wait()
        await switch.trigger("test")
        await task
        assert not switch.was_killed("finished")
        assert TraceWriter.read(tmp_path / "trace")[0].args["runs"] == []

    asyncio.run(scenario())


def test_terminates_real_process_tree(tmp_path: Path) -> None:
    async def scenario() -> None:
        switch = KillSwitch(TraceWriter(tmp_path / "trace"), tmp_path / "KILL")
        child = await asyncio.create_subprocess_exec(
            sys.executable,
            "-u",
            "-c",
            "import subprocess,sys,time; "
            "p=subprocess.Popen([sys.executable,'-c','import time; time.sleep(60)']); "
            "print(p.pid,flush=True); time.sleep(60)",
            stdout=asyncio.subprocess.PIPE,
            **process_group_options(),
        )
        assert child.stdout is not None
        grandchild = int(await asyncio.wait_for(child.stdout.readline(), 5))
        if os.name == "nt":
            import _winapi

            handle = _winapi.OpenProcess(0x100000, False, grandchild)
        switch.track_process(child)
        try:
            started = monotonic()
            await switch.trigger("test")
            assert monotonic() - started < 2
            assert child.returncode is not None
            if os.name == "nt":
                assert _winapi.WaitForSingleObject(handle, 0) == _winapi.WAIT_OBJECT_0
            else:
                result = await asyncio.to_thread(
                    subprocess.run,
                    ["ps", "-o", "stat=", "-p", str(grandchild)],
                    capture_output=True,
                    text=True,
                    timeout=2,
                    check=False,
                )
                assert not result.stdout.strip() or result.stdout.strip().startswith(
                    "Z"
                )
            print(f"Process tree confirmed exited in {monotonic() - started:.3f}s")
        finally:
            if child.returncode is None:
                child.kill()
                await child.wait()
            if os.name == "nt":
                _winapi.CloseHandle(handle)

    asyncio.run(scenario())
