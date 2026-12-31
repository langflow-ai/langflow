from __future__ import annotations

from typing import TYPE_CHECKING

from typing_extensions import override

from langflow.services.factory import ServiceFactory
from langflow.services.flow_events.service import FlowEventsService

if TYPE_CHECKING:
    from lfx.services.settings.service import SettingsService


class FlowEventsServiceFactory(ServiceFactory):
    def __init__(self) -> None:
        super().__init__(FlowEventsService)

    @override
    def create(self, settings_service: SettingsService):
        settings = settings_service.settings
        # Replicas share Redis, not their cache folders, so a Redis cache shares these records too.
        if settings.cache_type == "redis":
            from langflow.services.flow_events.redis_service import RedisFlowEventsService

            return RedisFlowEventsService.connect(
                url=settings.redis_url, host=settings.redis_host, port=settings.redis_port, db=settings.redis_db
            )
        return FlowEventsService(cache_dir=settings.cache_dir)
