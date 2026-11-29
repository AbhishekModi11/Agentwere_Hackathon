"""Read local deployment metadata and version diffs (R2.1)."""

import re

from firstresponder.schemas.tool_args import GetDeployDiffArgs, ListDeploysArgs
from firstresponder.schemas.tool_results import DeploysOutput, DiffOutput, ToolErrorCode
from firstresponder.tools import DEMO_SERVICE, SandboxTool, error_payload


class ListDeploys(SandboxTool):
    name = "list_deploys"
    output_model = DeploysOutput

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        query = ListDeploysArgs.model_validate(args)
        if query.service != DEMO_SERVICE:
            return error_payload(ToolErrorCode.INVALID_ARGUMENT)
        return await self.get_json("/ops/deploys", {"limit": query.limit})


class GetDeployDiff(SandboxTool):
    name = "get_deploy_diff"
    output_model = DiffOutput

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        query = GetDeployDiffArgs.model_validate(args)
        if (
            query.service != DEMO_SERVICE
            or re.fullmatch(r"[A-Za-z0-9_-]{1,128}", query.version) is None
        ):
            return error_payload(ToolErrorCode.INVALID_ARGUMENT)
        result = await self.get_json(f"/ops/deploys/{query.version}/diff")
        return (
            result
            if "error" in result or result.get("version") == query.version
            else {}
        )
