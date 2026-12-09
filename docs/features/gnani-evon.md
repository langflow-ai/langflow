# Use Gnani Evon in a flow

Install `lfx-bundles[gnani]` in the Langflow environment. Add **Gnani Evon** to the canvas and select a credential from Langflow global variables or enter a Gnani API key in the secret field. The default variable name is `GNANI_API_KEY`.

Connect **Chat Input** to **Input** and **Model Response** to **Chat Output**. For tool calling, connect the **Language Model** output to an Agent's model input. The component uses Evon v3.5 through Gnani's [Chat Completions API](https://docs.gnani.ai/api/LLM/chat-completions).
