"""Whether an armed trigger has a listener process to feed it.

A Track B trigger - Slack Socket Mode, Telegram ``getUpdates``, the Discord
gateway, a polled source - is fed only by ``langflow listeners``. The API arms
it and shows it as active either way, so with no listener running the trigger
looks healthy and never receives an event. The API reads these two answers to
say so on the trigger instead.

Neither answer is the ``listeners_mode`` setting alone. ``off`` is also the
supported shape where an operator runs ``langflow listeners`` as its own
service, which the API neither starts nor knows about. What that service does
do is announce itself in ``trigger_lease`` on every reconcile pass
(``replicas``), so a live presence row is the evidence that a listener exists.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

from langflow.services.deps import get_settings_service
from langflow.services.triggers.listeners import replicas
from langflow.services.triggers.listeners.adapters import ListenerTrigger, is_listener_kind, register_builtin_adapters

if TYPE_CHECKING:
    from sqlmodel.ext.asyncio.session import AsyncSession

    from langflow.services.database.models.trigger.model import Trigger


def needs_listener(row: Trigger) -> bool:
    """True when only the listener process delivers this trigger's events.

    Asks the supervisor's own question (``load_desired_state``) rather than
    restating it, so the two cannot drift: a trigger needs a listener exactly
    when a listener would pick it up. A schedule, an inbound webhook, and a
    source on a push mechanism are served by the API and answer False.
    """
    # The built-in adapters are registered by the listener's boot path, which
    # the API never runs. Registering is idempotent and loads no provider client.
    register_builtin_adapters()
    config = row.config or {}
    return is_listener_kind(
        ListenerTrigger(
            id=row.id,
            flow_id=row.flow_id,
            user_id=row.user_id,
            kind=row.kind,
            provider=row.provider,
            mechanism_id=config.get("mechanism_id"),
            config=config,
        )
    )


async def listener_running(session: AsyncSession) -> bool:
    """Whether a listener process serves this database, as far as the API can tell.

    ``subprocess`` mode is taken at its word: the API lifespan owns that child
    and restarts it, and a child that is still booting has not announced yet.
    Only ``off`` with no live replica means nothing is listening.
    """
    if get_settings_service().settings.listeners_mode != "off":
        return True
    return await replicas.live_replicas(session) > 0
