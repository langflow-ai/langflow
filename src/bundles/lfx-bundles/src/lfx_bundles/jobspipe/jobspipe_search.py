"""Search live job postings with JobsPipe."""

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
DEFAULT_LIMIT = 10
MAX_POSTED_DAYS = 365


class JobsPipeSearchComponent(Component):
    """Search JobsPipe's normalized job postings and return one row per job."""

    display_name = "JobsPipe Job Search"
    description = "Search live job postings from 57 sources across 160+ countries with JobsPipe."
    documentation = f"{DOCUMENTATION_URL}/api-reference/jobs-search"
    icon = "briefcase"
    name = "JobsPipeSearch"

    inputs = [
        SecretStrInput(
            name="api_key",
            display_name="JobsPipe API Key",
            info=API_KEY_INFO,
            required=True,
        ),
        MessageTextInput(
            name="job_titles",
            display_name="Job Titles",
            info="Match postings whose title contains any of these, comma-separated, such as data engineer, analytics.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="country_codes",
            display_name="Country Codes",
            info="Only postings in these countries, as comma-separated ISO alpha-2 codes, such as US, GB, DE.",
            tool_mode=True,
        ),
        MessageTextInput(
            name="locations",
            display_name="Locations",
            info="Match postings whose city or region contains any of these, comma-separated, such as Seattle, WA.",
            advanced=True,
            tool_mode=True,
        ),
        BoolInput(
            name="remote_only",
            display_name="Remote Only",
            info="Only return remote postings.",
            value=False,
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="seniority",
            display_name="Seniority",
            info="Match any of these seniority levels, comma-separated, such as senior, director. "
            "Postings that do not state a level are left out.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="skills",
            display_name="Skills",
            info="Match postings tagged with any of these skill slugs, comma-separated, such as python, kubernetes.",
            advanced=True,
            tool_mode=True,
        ),
        MessageTextInput(
            name="company_names",
            display_name="Company Names",
            info="Only postings at these companies, comma-separated, such as Stripe, Datadog.",
            advanced=True,
            tool_mode=True,
        ),
        IntInput(
            name="min_salary_usd",
            display_name="Min Salary (USD)",
            info="Only postings whose posted annual salary reaches this amount in US dollars. 0 means no minimum. "
            "Postings without a posted salary are left out when this is set.",
            value=0,
            advanced=True,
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
        Output(display_name="Table", name="dataframe", method="search_dataframe"),
    ]

    def build_payload(self) -> dict[str, object]:
        """Translate the inputs into a ``POST /v1/jobs/search`` body; unset inputs add no filter."""
        payload: dict[str, object] = {"limit": clamp(self.limit, 1, MAX_LIMIT, DEFAULT_LIMIT)}
        for field, key in (
            ("job_titles", "job_title_or"),
            ("locations", "job_location_or"),
            ("seniority", "job_seniority_or"),
            ("skills", "skills_or"),
            ("company_names", "company_name_or"),
        ):
            values = split_list(getattr(self, field, None))
            if values:
                payload[key] = values
        countries = [code.upper() for code in split_list(self.country_codes)]
        if countries:
            payload["job_country_code_or"] = countries
        if self.remote_only:
            payload["remote"] = True
        min_salary = clamp(self.min_salary_usd, 0, 2**31 - 1, 0)
        if min_salary:
            payload["min_salary_usd"] = min_salary
        days = clamp(self.posted_within_days, 0, MAX_POSTED_DAYS, 0)
        if days:
            payload["posted_at_max_age_days"] = days
        return payload

    def search(self) -> list[Data]:
        """Return one ``Data`` per posting, with the title and company as ``text``."""
        try:
            jobs, metadata = run_job_search(
                self.build_payload(),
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

    def search_dataframe(self) -> DataFrame:
        """Return the postings as a table, one row per job."""
        return DataFrame(self.search())
