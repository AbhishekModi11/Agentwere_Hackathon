"""Append one inert message to the local mock channel (R4.5, R10.2)."""

import asyncio
import json
from pathlib import Path

from firstresponder.schemas.tool_args import PostChannelArgs
from firstresponder.schemas.tool_results import (
    ChannelOutput,
    ChannelPayload,
    ToolErrorCode,
)
from firstresponder.tools import error_payload
from firstresponder.tools._channel_file import append_message


class PostChannel:
    name = "post_channel"
    output_model = ChannelOutput
    read_only: bool = False

    def __init__(self, timeout_s: float) -> None:
        self.timeout_s = timeout_s
        self.directory = Path.cwd().resolve() / "out"

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        message = PostChannelArgs.model_validate(args)
        line = (json.dumps(message.model_dump(), ensure_ascii=True) + "\n").encode(
            "ascii"
        )
        if not await asyncio.to_thread(append_message, self.directory, line):
            return error_payload(ToolErrorCode.INVALID_ARGUMENT)
        return ChannelPayload(posted=True, truncated=False).model_dump(mode="json")
