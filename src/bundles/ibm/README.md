# lfx-ibm

This Langflow extension provides the IBM Bob model provider and components for Db2, watsonx.ai, and watsonx.data.

This bundle ships five components:

* **`DB2VectorStoreComponent`** — wraps the `DB2VS` LangChain-compatible
  vector store and exposes Db2's native vector search through Langflow's
  standard vector-store palette entry.
* **`WatsonxAIComponent`** — chat/text-generation against IBM watsonx.ai
  foundation models via `langchain-ibm`'s `ChatWatsonx`.
* **`WatsonxEmbeddingsComponent`** — embeddings via watsonx.ai's
  `WatsonxEmbeddings` model.
* **`WatsonxDataPrestoComponent`** — run SQL on a watsonx.data Presto engine
  (Iceberg lakehouse, federated sources, Confluent Tableflow tables) and get
  a DataFrame back; `presto-python-client` DBAPI with `ibmlhapikey` /
  IAM-API-key or basic auth and an optional CA bundle.
* **`WatsonxDataMCPComponent`** — a preset MCP toolset for the watsonx.data
  remote MCP server (`/api/v2/mcp/`): `LIST_/QUERY_DOCUMENT_LIBRARY`,
  `LIST_/QUERY_DOCUMENT_SET`, `LIST_/QUERY_DATA_ASSETS` for an Agent, with
  bearer-token or IBM Cloud API-key (IAM exchange) authentication.

It follows the documented porting recipe in
[`src/bundles/PORTING.md`](../PORTING.md).

## Install

```bash
pip install lfx-ibm
```

The bundle is registered automatically via the `langflow.extensions`
entry-point. After install, restart your Langflow server; the
components appear in the palette under the `ibm` bundle group.

> **Platform notes:**
> * The `ibm-db` driver does not ship a prebuilt wheel for
>   `linux/aarch64`; the dep is gated with a marker so `pip install`
>   succeeds on that architecture, but `DB2VectorStoreComponent` will
>   fail to build the vector store at runtime there. Use an x86_64 image
>   or install `ibm-db` from source if you need Db2 on aarch64.
> * `ibm-watsonx-ai` (>=1.5.13) and `langchain-ibm` (>=1.1.0) added Python 3.14
>   support upstream, so the watsonx components work on the supported
>   stable Python versions (3.11–3.14).
>   Earlier releases capped at `<3.14`;
>   the bundle pins were bumped to pick up the 3.14-capable builds.
> * Python 3.15 support is in preview. `ibm-watsonx-ai`, `langchain-ibm`, and
>   the `ibm-watsonx-orchestrate-*` clients don't support Python 3.15 yet, so
>   the bundle doesn't install them there. The watsonx.ai components still
>   appear in the palette, but they raise an error when they run, and
>   deployments to watsonx Orchestrate are unavailable. The Db2 and
>   watsonx.data components aren't affected.

## Use IBM Bob in an Agent

1. Create an **Inference** API key for your team in your IBM Bob subscription. [IBM Bob API keys](https://bob.ibm.com/docs/ide/account/api-keys)
2. In Langflow, open **Settings → Model Providers → IBM Bob**, enter the key, and save. Enable the `premium` model.
3. Open a flow with **Chat Input → Agent → Chat Output**. Select **IBM Bob → premium** in the Agent's model picker.
4. Try asking the Agent to use the Calculator to multiply 37 by 43. In the Playground, look for the tool call and its result of 1591.

Langflow sends the conversation and tool definitions to Bob's hosted inference service. The Agent executes connected tools in Langflow and sends their results back to Bob. Each tool uses its own configured connection. To run the same Agent from an event, pass the relevant event text from an existing Langflow trigger to the Agent's input.

## Develop

```bash
cd src/bundles/ibm
pip install -e .
lfx extension validate src/lfx_ibm
```

## Manifest

The extension manifest is shipped at `src/lfx_ibm/extension.json` and
points at the bundle at `components/ibm`. Components register under the
canonical namespaced IDs:

* `ext:ibm:DB2VectorStoreComponent@official`
* `ext:ibm:WatsonxAIComponent@official`
* `ext:ibm:WatsonxEmbeddingsComponent@official`
* `ext:ibm:WatsonxDataPrestoComponent@official`
* `ext:ibm:WatsonxDataMCPComponent@official`

## Migration

Saved flows referencing the legacy bare class names
(`DB2VectorStoreComponent`, `WatsonxAIComponent`,
`WatsonxEmbeddingsComponent`) or the old import paths
(`lfx.components.ibm.<module>.<Class>` and the package-level
`lfx.components.ibm.<Class>` forms) are rewritten to the new namespaced
IDs by the migration table in
`src/lfx/src/lfx/extension/migration/migration_table.json`.
