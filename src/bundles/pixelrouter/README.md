# Pixel Router extension

Install this directory into the Langflow environment with `uv pip install ./src/bundles/pixelrouter` from the repository root and restart Langflow. Add Pixel Router, set a [sandbox key](https://pixelrouter.ai/dashboard?tab=keys), and connect a text prompt. Sandbox outputs are saved samples. Choose image or video, the aspect ratio and a maximum USD amount per run. Use Auto or enter a model ID such as `google/nano-banana-3`.

The Data output contains a temporary HTTPS `url`, `model`, receipt `id`, `sandbox` flag and `cost_usd`. Treat the URL as private. A live key requires **Allow live charges**. Live runs send your text to Pixel Router and its selected provider and spend your balance. Cancelling a flow does not cancel the running worker or the remote generation. If polling times out after 15 minutes, check activity before rerunning.

Run the offline tests with `python -m pytest src/bundles/pixelrouter/tests` in the installed environment.
