"""Face Transform components."""

from lfx_acedatacloud.components.base import (
    AceGenerationComponent,
    generation_inputs,
)


class FaceTransformComponent(AceGenerationComponent):
    display_name = "Face Transform"
    description = "Run a Face Transform action with an Ace Data Cloud application key that has access to that API."
    icon = "Bot"
    service_name = "face_transform"
    inputs = generation_inputs("face_transform")
