"""Execute one gateway-authorized rollback in the local sandbox (R3.2, R4.4)."""

import asyncio
import os
import re
from pathlib import Path

from firstresponder.killswitch import KillSwitch, _kill_process, process_group_options
from firstresponder.schemas.tool_args import RollbackArgs
from firstresponder.tools import DEMO_SERVICE
from firstresponder.tools.health import CurrentVersion

_COMPOSE = Path(__file__).resolve().parents[3] / "docker-compose.yml"


class Rollback:
    name = "rollback"
    output_model = CurrentVersion
    read_only = False

    def __init__(self, timeout_s: float, killswitch: KillSwitch) -> None:
        self.timeout_s = timeout_s
        self.killswitch = killswitch

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        """Use a fixed command; deploy-cli checks membership in its deploy manifest."""
        query = RollbackArgs.model_validate(args)
        version = query.to_version
        if (
            query.service != DEMO_SERVICE
            or re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}", version) is None
        ):
            raise ValueError("Invalid sandbox rollback target")
        if self.killswitch.is_engaged():
            raise OSError("Kill switch engaged")

        env = os.environ.copy()
        env.pop("DOCKER_CONTEXT", None)
        env.pop("DOCKER_HOST", None)
        env.pop("DOCKER_TLS_VERIFY", None)
        local_host = (
            "npipe:////./pipe/docker_engine"
            if os.name == "nt"
            else "unix:///var/run/docker.sock"
        )
        launch = asyncio.create_task(
            asyncio.create_subprocess_exec(
                "docker",
                "--host",
                local_host,
                "compose",
                "-f",
                str(_COMPOSE),
                "-p",
                "firstresponder-sandbox",
                "run",
                "--rm",
                "--no-deps",
                "-T",
                "deploy-cli",
                "rollback",
                version,
                cwd=_COMPOSE.parent,
                env=env,
                stdin=asyncio.subprocess.DEVNULL,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.DEVNULL,
                **process_group_options(),
            )
        )
        cancelled = False
        try:
            proc = await asyncio.shield(launch)
        except asyncio.CancelledError:
            cancelled = True
            proc = await launch
        self.killswitch.track_process(proc)
        try:
            if cancelled:
                raise asyncio.CancelledError
            if await proc.wait() != 0:
                raise OSError("Rollback process did not confirm completion")
        finally:
            if proc.returncode is None and not self.killswitch.is_engaged():
                try:
                    async with asyncio.timeout(1.5):
                        await _kill_process(proc)
                except (OSError, RuntimeError, TimeoutError) as exc:
                    raise OSError("Could not confirm rollback process exit") from exc
            if proc.returncode is not None:
                self.killswitch.untrack_process(proc)
        return {"version": version}
