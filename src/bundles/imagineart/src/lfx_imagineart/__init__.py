"""lfx-imagineart: ImagineArt Image Generation bundle.

This package is the distribution unit ``lfx-imagineart``.  At runtime
Langflow's loader discovers ``extension.json`` shipped alongside this
``__init__.py`` and registers ``ImagineArtImageGenerationComponent``
under the namespaced ID
``ext:imagineart:ImagineArtImageGenerationComponent@official``.

ImagineArt (https://imagine.art) generates images from text prompts;
the component calls its API directly with ``httpx`` and needs only a
user-supplied API key, so the bundle carries no vendor SDK dependency.
"""

from lfx_imagineart.components.imagineart.imagineart_image_generation import (
    ImagineArtImageGenerationComponent,
)

__all__ = ["ImagineArtImageGenerationComponent"]
