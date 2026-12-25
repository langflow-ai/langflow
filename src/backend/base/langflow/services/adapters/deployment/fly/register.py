"""Register the Fly.io deployment adapter."""

from lfx.services.adapters.registry import register_adapter
from lfx.services.adapters.schema import AdapterType

from langflow.services.adapters.deployment.fly.constants import FLY_DEPLOYMENT_ADAPTER_KEY
from langflow.services.adapters.deployment.fly.service import FlyDeploymentService

register_adapter(
    AdapterType.DEPLOYMENT,
    FLY_DEPLOYMENT_ADAPTER_KEY,
)(FlyDeploymentService)
