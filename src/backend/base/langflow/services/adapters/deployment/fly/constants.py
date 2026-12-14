"""Constants for the Fly.io deployment adapter."""

from __future__ import annotations

import os

from lfx.services.adapters.deployment.schema import DeploymentType

from langflow.services.database.models.deployment_provider_account.schemas import DeploymentProviderKey

FLY_DEPLOYMENT_ADAPTER_KEY = DeploymentProviderKey.FLY.value
SUPPORTED_ADAPTER_DEPLOYMENT_TYPES: frozenset[DeploymentType] = frozenset({DeploymentType.AGENT})

# https://fly.io/docs/machines/api/
FLY_MACHINES_API_URL = "https://api.machines.dev"
FLY_DEFAULT_ORG_SLUG = "personal"
FLY_DEFAULT_REGION = "iad"

# The deployed server is the stock Langflow image. Override the tag to pin the
# server to the version of the Langflow that builds the flows.
FLY_LANGFLOW_IMAGE = os.getenv("LANGFLOW_FLY_DEPLOYMENT_IMAGE", "langflowai/langflow:latest")
FLY_LANGFLOW_INTERNAL_PORT = 7860
FLY_LANGFLOW_DATA_PATH = "/app/data"
FLY_VOLUME_NAME = "langflow_data"
FLY_VOLUME_SIZE_GB = 1
# Langflow does not boot in less than about 2 GB of memory.
FLY_GUEST = {"cpu_kind": "shared", "cpus": 2, "memory_mb": 2048}

FLY_APP_NAME_PREFIX = "lf-"
FLY_APP_NAME_MAX_LENGTH = 40

# Machine metadata is where the adapter keeps non-secret deployment state, so
# that the Fly app is the only source of truth for a deployment.
METADATA_MANAGED_BY = "langflow_managed_by"
METADATA_MANAGED_BY_VALUE = "langflow"
METADATA_DISPLAY_NAME = "langflow_display_name"
METADATA_DESCRIPTION = "langflow_description"
METADATA_FLOWS = "langflow_flows"

# Secrets of the deployed server. They live in the Fly app, never in Langflow.
SECRET_SUPERUSER_PASSWORD = "LANGFLOW_SUPERUSER_PASSWORD"  # noqa: S105  # pragma: allowlist secret
SECRET_API_KEY = "LANGFLOW_API_KEY"  # noqa: S105  # pragma: allowlist secret

HEALTH_CHECK_PATH = "/health_check"
BOOT_TIMEOUT_SECONDS = 300
BOOT_POLL_INTERVAL_SECONDS = 5
# Fly Proxy suspends the Machine when no request is in flight and resumes it on
# the next one, so an idle deployment costs storage only.
FLY_AUTOSTOP = "suspend"
MACHINE_STATE_STARTED = "started"
WAKE_TIMEOUT_SECONDS = 30
REQUEST_TIMEOUT_SECONDS = 60
# Fly limits how often one Machine can be changed. Back-to-back changes are retried.
RATE_LIMIT_RETRIES = 3
RATE_LIMIT_BACKOFF_SECONDS = 1.5
RUN_TIMEOUT_SECONDS = 300
