"""Read bounded local application logs (R2.1)."""

from firstresponder.schemas.tool_args import ReadLogsArgs
from firstresponder.schemas.tool_results import LogsOutput, ToolErrorCode
from firstresponder.tools import DEMO_SERVICE, SandboxTool, error_payload


class ReadLogs(SandboxTool):
    name = "read_logs"
    output_model = LogsOutput

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        query = ReadLogsArgs.model_validate(args)
        if query.service != DEMO_SERVICE:
            return error_payload(ToolErrorCode.INVALID_ARGUMENT)
        params: dict[str, str | int] = {
            "since_minutes": query.since_minutes,
            "limit": query.limit,
        }
        if query.level is not None:
            params["level"] = query.level
        return await self.get_json("/ops/logs", params)
