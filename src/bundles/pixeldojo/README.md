# PixelDojo Media for Langflow

Install with `pip install .` in the Langflow environment and restart Langflow. Check discovery with `lfx extension list`. With pytest installed, run `python -m pytest tests/test_media.py` from this directory for offline tests.

Add PixelDojo Media to a flow and select a secret variable for the API key. Choose Generate Image, Edit Image, Generate Video or Animate Image and enter a prompt. Edits and animation require an HTTPS image URL. Video runs for 1–20 seconds at 720p. Generation sends prompts and reference URLs to PixelDojo and spends credits.

Use a separate instance set to Check Job with the returned job_id to retrieve status and the completed URL. Poll that instance only. Rerunning a generation submits another paid job.

Administrators can block paid submissions with `integrations.pixeldojo.media.generate` while allowing Check Job through `integrations.pixeldojo.media.status`.
