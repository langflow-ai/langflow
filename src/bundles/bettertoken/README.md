# lfx-bettertoken

BetterToken as a standalone Langflow Extension Bundle.

Ships the **BetterToken** language model component for [BetterToken](https://bettertoken.ai/en/), a paid multi-model AI API gateway (prepaid usage-based balance with optional monthly plans; no free tier) exposing an OpenAI-compatible API at `https://bettertoken.ai/v1`.

The component reuses `langchain_openai.ChatOpenAI`, fetches the live model catalog from `GET https://bettertoken.ai/v1/models`, and outputs either a **Model Response** (`Message`) or a **Language Model** (`LanguageModel`) for downstream components such as Agents.

## Install

```bash
pip install lfx-bettertoken
```

The bundle is discovered automatically via the `langflow.extensions` entry-point. After install, restart Langflow; the component appears under the `BetterToken` bundle.

You will need a funded BetterToken API key (<https://bettertoken.ai/en/>) to run the component. By default it reads the `BETTERTOKEN_API_KEY` environment variable. See <https://docs.bettertoken.ai/> for full API reference.

## Develop

```bash
cd src/bundles/bettertoken
pip install -e .
lfx extension validate src/lfx_bettertoken
pytest tests/
```
