"""List a company's open job postings with JobsPipe."""

from __future__ import annotations

from lfx.custom.custom_component.component import Component
from lfx.io import BoolInput, FloatInput, IntInput, MessageTextInput, Output, SecretStrInput
from lfx.log.logger import logger
from lfx.schema.data import Data
from lfx.schema.dataframe import DataFrame

from lfx_bundles.jobspipe.jobspipe_common import (
    API_KEY_INFO,
    DEFAULT_TIMEOUT_SECONDS,
    DOCUMENTATION_URL,
    JobsPipeAPIError,
    clamp,
    run_job_search,
    split_list,
)

MAX_LIMIT = 100
DEFAULT_LIMIT = 25
MAX_POSTED_DAYS = 365


class JobsPipeCompanyJobsComponent(Component):
    """Return the postings of one or more named companies, newest first."""

    display_name = "JobsPipe Company Jobs"
    description = "List the job postings of specific companies with JobsPipe, to see what they are hiring for."
    documentation = f"{DOCUMENTATION_URL}/guides/monitor-companies"
    icon = "briefcase"
    name = "JobsPipeCompanyJobs"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="JobsPipe API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="company_names",
            display_name="Company Names",
            info="The companies to list postings for, comma-separated, such as Stripe, Datadog.",
            required=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="job_titles",
            display_name="Job Titles",
            info="Only postings whose title contains any of these, comma-separated, such as engineer, designer.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="posted_within_days",
            display_name="Posted Within (days)",
            info=f"Only postings newer than this many days, up to {MAX_POSTED_DAYS}. 0 means any age.",
            value=0,
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="limit",
            display_name="Max Results",
            info=f"The number of postings to return, from 1 to {MAX_LIMIT}. Your plan's page size caps this "
            "(25 on the Free plan). Each new posting costs one credit.",
            value=DEFAULT_LIMIT,
            advanced=True,
        ),
        BoolInput(
            name="include_description",
            display_name="Include Description",
            info="Add the full posting text to each row. Rows are much larger with it.",
            value=False,
            advanced=True,
        ),
        FloatInput(
            name="timeout",
            display_name="Timeout (seconds)",
            info="How long to wait for JobsPipe to answer.",
            value=DEFAULT_TIMEOUT_SECONDS,
            advanced=True,
        ),
    ]

    outputs = [
        Output(display_name="Table", name="dataframe", method="company_jobs_dataframe"),
    ]

    def company_jobs(self) -> list[Data]:
        """Return one ``Data`` per posting at the named companies."""
        companies = split_list(self.company_names)
        if not companies:
            error = "Enter at least one company name."
            self.status = error
            return [Data(data={"error": error, "text": error})]

        payload: dict[str, object] = {
            "company_name_or": companies,
            "limit": clamp(self.limit, 1, MAX_LIMIT, DEFAULT_LIMIT),
        }
        titles = split_list(self.job_titles)
        if titles:
            payload["job_title_or"] = titles
        days = clamp(self.posted_within_days, 0, MAX_POSTED_DAYS, 0)
        if days:
            payload["posted_at_max_age_days"] = days

        try:
            jobs, metadata = run_job_search(
                payload,
                api_key=self.api_key,
                timeout=float(self.timeout or DEFAULT_TIMEOUT_SECONDS),
                include_description=bool(self.include_description),
            )
        except JobsPipeAPIError as exc:
            logger.error(str(exc))
            self.status = str(exc)
            return [Data(data={"error": str(exc), "text": str(exc)})]

        data = [
            Data(data={**job, "text": f"{job.get('job_title', '')} at {job.get('company', '')}".strip()})
            for job in jobs
        ]
        remaining = metadata.get("credits_remaining")
        self.status = f"Found {len(data)} jobs." + (f" {remaining} credits remaining." if remaining is not None else "")
        return data

    def company_jobs_dataframe(self) -> DataFrame:
        """Return the postings as a table, one row per job."""
        return DataFrame(self.company_jobs())
