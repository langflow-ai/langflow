# Generate an audio message with Gnani Timbre

Install `lfx-bundles` in your Langflow environment to load the Gnani components.

Connect **Chat Input** or a model response to the **Text** input on **Gnani Timbre**. Select a Gnani API key and connect **Audio Message** to **Chat Output** for playback.

Choose a model before choosing a voice. Timbre v3.0 and v2.5 have separate catalogs, and each offers slow, normal, and fast speed settings. Both models accept automatic language selection. Hinglish (`hi-en`) is available on v2.5.

The component returns a complete WAV, MP3, or Ogg Opus recording at 24 kHz in a Langflow audio content block. Each [REST synthesis request](https://docs.gnani.ai/api/TTS/tts-inference) accepts up to 2,048 characters.
