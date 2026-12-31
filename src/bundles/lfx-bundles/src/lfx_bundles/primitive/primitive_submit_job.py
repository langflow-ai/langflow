"""Submit one approved job outside the agent's tool loop."""

from __future__ import annotations

import json
import re

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, MultilineInput, Output, SecretStrInput, StrInput
from lfx.schema.data import Data

from lfx_bundles.primitive.primitive_common import (
    JOB,
    VERSION,
    PrimitiveError,
    check_project,
    client,
    request,
    validate_run,
)

MAX_BYTES = 256 * 1024


class PrimitiveSubmitJobComponent(Component):
    """Send one approved input revision and return its reusable receipt."""

    display_name = "Primitive Submit Job"
    description = "Submit an approved development job once. Save the receipt for later status checks."
    icon = "Cpu"
    name = "PrimitiveSubmitJob"
    documentation = "https://docs.langflow.org/bundles-primitive"

    inputs = [
        SecretStrInput(name="api_key", display_name="Primitive API Key", required=True, info="Requires read and run."),
        StrInput(name="project_id", display_name="Project ID", required=True),
        StrInput(name="job_name", display_name="Job Name", required=True),
        StrInput(name="version_id", display_name="Reviewed Version ID", required=True),
        StrInput(
            name="request_key",
            display_name="Request Key",
            required=True,
            info="Store a unique key with the approved input. Reuse it only for that same revision.",
        ),
        MultilineInput(name="job_input", display_name="Input JSON", required=True, info="Non-sensitive JSON object."),
        BoolInput(
            name="approved",
            display_name="Allow Submission",
            value=False,
            info="Enables a credit-consuming submission each time the flow executes. Keep this outside the agent loop.",
        ),
    ]
    outputs = [Output(name="receipt", display_name="Receipt", method="submit_job", tool_mode=False)]

    async def submit_job(self) -> Data:
        """Check the target before submitting. A deployment can still race the POST."""
        if not self.approved:
            msg = "Review the job, input and credit budget before enabling Allow Submission."
            raise PrimitiveError(msg)
        if not JOB.fullmatch(self.job_name) or not VERSION.fullmatch(self.version_id):
            msg = "Check the job and reviewed version."
            raise PrimitiveError(msg)
        if not re.fullmatch(r"[A-Za-z0-9_.:/-]{1,128}", self.request_key):
            msg = "Use a stable request key of 1 to 128 letters, digits or _ . : / - characters."
            raise PrimitiveError(msg)
        try:
            value = json.loads(self.job_input)
            payload = json.dumps({"input": value}, allow_nan=False, separators=(",", ":")).encode()
        except (ValueError, TypeError, RecursionError):
            msg = "Provide valid JSON for the job."
            raise PrimitiveError(msg) from None
        if not isinstance(value, dict) or len(payload) > MAX_BYTES:
            msg = "Send a JSON object with the entire request within 256 KiB."
            raise PrimitiveError(msg)
        async with client(self.api_key, self.project_id) as api:
            await check_project(api, self.project_id, submit=True)
            jobs = (await request(api, "jobs")).get("items")
            if not isinstance(jobs, list) or not any(
                isinstance(job, dict)
                and job.get("name") == self.job_name
                and job.get("activeVersionId") == self.version_id
                for job in jobs
            ):
                msg = "Check the active job version before submitting."
                raise PrimitiveError(msg)
            run = await request(api, f"jobs/{self.job_name}/runs", payload=payload, key=self.request_key)
        validate_run(run, self.job_name, self.version_id)
        self.status = "Job accepted. Save the receipt."
        return Data(
            data={
                "project_id": self.project_id,
                "job": self.job_name,
                "version_id": self.version_id,
                "run_id": run["id"],
            }
        )
