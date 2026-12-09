# Transcribe an audio clip with Gnani Prisma

Install `lfx-bundles` in your Langflow environment to load the Gnani components.

Add **Gnani Prisma** to a flow, select your Gnani API key, and upload a WAV, MP3, OGG, FLAC, AAC, or M4A recording up to 30 seconds long. Connect **Transcript** to **Chat Output** or a language model.

Prisma v3.0 accepts automatic detection (`indic-auto`) or up to four language hints. Prisma v2.5 requires one explicit language. The component uses [REST transcription](https://docs.gnani.ai/api/STT/speech-to-text) and returns a text message. Silence can produce an empty transcript.
