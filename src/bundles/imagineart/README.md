# lfx-imagineart

ImagineArt image generation component as a standalone Langflow Extension Bundle.

The bundle ships a single component, `ImagineArtImageGenerationComponent`,
which generates an image from a text prompt through the
[ImagineArt API](https://platform.imagine.art/docs) and returns the image
URL. It calls the API directly with `httpx` and needs only a user-supplied
API key, so it carries no vendor SDK dependency.

## Install

```bash
pip install lfx-imagineart
```

The bundle is registered automatically via the `langflow.extensions`
entry-point. After install, restart your Langflow server; the
`ImagineArtImageGenerationComponent` will appear in the palette's
**Bundles** section under **ImagineArt**.

## Configure

Set the **ImagineArt API Key** input to your own key from
[platform.imagine.art](https://platform.imagine.art). The component is
optional and does nothing until a key is supplied, so it changes nothing
for anyone who does not use it. Pick a model (`imagineart-2.0` by
default, or `imagineart-1.5-pro`, `imagineart-1.5`, `z-image-turbo`) and
an aspect ratio; generation is asynchronous, so the component submits the
prompt and polls until the image is ready.

In tool mode, the component exposes a single tool named
`imagineart_generate_image`.

## Develop

```bash
cd src/bundles/imagineart
pip install -e .
lfx extension validate src/lfx_imagineart
```

## Manifest

The extension manifest is shipped at `src/lfx_imagineart/extension.json`
and points at the bundle at `components/imagineart`. The component
registers under the canonical namespaced ID
`ext:imagineart:ImagineArtImageGenerationComponent@official`.
