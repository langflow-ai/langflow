# Meshy for Langflow

Install the bundle into the same Python environment as Langflow, then
add the Meshy component to a flow. Provide a Meshy API key through the secret
input. To submit a text or image generation request, enable **Allow Paid
Generation**. The component uses the latest standard model and returns a task ID.
Use **Task status** with that ID and generation type to get a GLB download link
when the task succeeds. **Balance** reports the available API credits.
