"""Fly.io deployment adapter package.

A Fly deployment is one Fly app that runs the stock Langflow image in
backend-only mode with the selected flows of one project loaded into it.
"""

from langflow.services.adapters.deployment.fly.service import FlyDeploymentService

__all__ = ["FlyDeploymentService"]
