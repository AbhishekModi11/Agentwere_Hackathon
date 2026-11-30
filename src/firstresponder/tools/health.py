"""Read the active version from the sandbox health endpoint (R3.3, R4.4)."""

from pydantic import Field, RootModel

from firstresponder.schemas.tool_args import ServiceArgs, StrictModel
from firstresponder.schemas.tool_results import ToolError, ToolErrorCode
from firstresponder.tools import DEMO_SERVICE, SandboxTool, error_payload


class CurrentVersion(StrictModel):
    version: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9_-]{0,127}$")


class CurrentVersionOutput(RootModel[CurrentVersion | ToolError]):
    pass


class GetCurrentVersion(SandboxTool):
    name = "get_current_version"
    output_model = CurrentVersionOutput
    read_only = True

    async def run(self, args: dict[str, object]) -> dict[str, object]:
        """Read only the version of the supported sandbox service (R4.4)."""
        query = ServiceArgs.model_validate(args)
        if query.service != DEMO_SERVICE:
            return error_payload(ToolErrorCode.INVALID_ARGUMENT)
        return await self.get_json("/health")
