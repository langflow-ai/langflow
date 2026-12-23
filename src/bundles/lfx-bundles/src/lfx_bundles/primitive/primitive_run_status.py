"""Expose a read-only status tool bound to an operator-supplied receipt."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, JSONInput, Output, SecretStrInput, StrInput
from lfx.schema.data import Data

from lfx_bundles.primitive.primitive_common import (
    JOB,
    PENDING,
    RUN,
    VERSION,
    PrimitiveError,
    check_project,
    client,
    request,
    validate_run,
)


class PrimitiveRunStatusComponent(Component):
    """Read one specific saved run even if the active job version has since changed."""

    display_name = "Primitive Run Status"
    description = "Read the saved run once. Pending means check the same receipt later. Never resubmit to check status."
    icon = "Cpu"
    name = "PrimitiveRunStatus"
    documentation = "https://docs.langflow.org/bundles-primitive"

    inputs = [
        SecretStrInput(name="api_key", display_name="Primitive API Key", required=True, info="Use a read-only key."),
        StrInput(name="project_id", display_name="Project ID", required=True),
        JSONInput(name="saved_receipt", display_name="Saved Receipt", required=True, info="Load a trusted receipt."),
        BoolInput(
            name="allow_output",
            display_name="Allow Inline Output",
            info="Enable only for results approved for the agent to read.",
            value=False,
        ),
        BoolInput(
            name="include_output",
            display_name="Include Output",
            info="Request the inline result when the job succeeds and the flow owner allows it.",
            value=False,
            tool_mode=True,
        ),
    ]
    outputs = [Output(name="result", display_name="Run Status", method="check_run", cache=False)]

    async def check_run(self) -> Data:
        """Return a small, bounded set of status fields. Never return partial output."""
        receipt = self.saved_receipt.data if isinstance(self.saved_receipt, Data) else self.saved_receipt
        if not isinstance(receipt, dict):
            receipt = {}
        run_id, job, version = (receipt.get(field) for field in ("run_id", "job", "version_id"))
        if (
            receipt.get("project_id") != self.project_id
            or not isinstance(run_id, str)
            or not RUN.fullmatch(run_id)
            or not isinstance(job, str)
            or not JOB.fullmatch(job)
            or not isinstance(version, str)
            or not VERSION.fullmatch(version)
        ):
            msg = "Supply the original receipt from this project."
            raise PrimitiveError(msg)
        async with client(self.api_key, self.project_id) as api:
            await check_project(api, self.project_id)
            run = await request(api, f"runs/{run_id}")
        validate_run(run, job, version)
        if run["id"] != run_id:
            msg = "Primitive returned a different run."
            raise PrimitiveError(msg)
        status = run["status"]
        available = status == "succeeded" and run.get("output") is not None
        result = {"status": status, "pending": status in PENDING, "has_inline_output": available}
        if available and self.allow_output and self.include_output:
            result["output"] = run["output"]
        self.status = status
        return Data(data=result)
