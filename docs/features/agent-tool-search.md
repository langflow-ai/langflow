# Agent tool search

## Behavior

Each model call sends the full schema of every tool the Agent binds. An Agent with many tools spends thousands of tokens on schemas each step. Above a threshold, tool search sends only a few schemas plus a `search_tools` tool, and lists the other tools by name in the system prompt.

The Agent's **Tool Search Threshold** input (`tool_search_threshold`, advanced, default 30) sets the threshold. `0` turns tool search off. The ALTK Agent doesn't get the input.

- The count includes every tool the Agent binds: wired tools, catalog tools, and the built-ins (Current Date, Calculator).
- At or below the threshold, the Agent adds no middleware, so model requests are the same as without tool search.
- Above it, `ToolSearchMiddleware` (`src/lfx/src/lfx/components/models_and_agents/agent_helpers/tool_search_middleware.py`) changes each model request:
  - Full schemas go only to the always-loaded tools, the tools found by a search earlier in the run, and `search_tools`.
  - The always-loaded tools are the built-ins and the catalog tools whose row has `searchable: false`. A row without `searchable` is searchable. When another tool already has a built-in's name (for example a catalog Calculator), the built-in is skipped and that tool is always loaded instead.
  - The system prompt gets a `# More tools` block that lists every other tool once, by name and the first line of its description. The block doesn't change during a run, so the provider's prompt cache keeps working.
  - If the prompt contains the default line "Only call tools listed in your available tools this turn.", the line is reworded to allow tools loaded with `search_tools`. The line is reworded only while tool search is on.
- Tool search does nothing when every tool is always loaded, or when a wired tool is already named `search_tools`.

### Anthropic models

On the direct Anthropic API (`ChatAnthropic`, `_llm_type` `anthropic-chat`), the signature of a thinking block covers the request's tools list, so a list that grows after a search fails the next call with HTTP 400. On these models the list stays the same for the whole run instead:

- Every tool is sent. The deferred tools carry `defer_loading: true`, so Anthropic keeps their schemas out of context.
- For each request, a `search_tools` result that found tools is sent as `tool_reference` blocks only, one per found tool. Anthropic then loads those tools' schemas. Anthropic refuses text next to `tool_reference` blocks, and the references load the same schemas the text lists.
- A result with no match stays text. The run's own history keeps the text; only the request copy is converted.

Other providers, including Anthropic through other transports such as Bedrock, get the narrowed list described above.

## `search_tools`

`search_tools(query)` searches the tools listed under **More tools**:

- A query that equals a tool's name (ignoring case) returns that tool.
- Otherwise each word of the query is matched against each tool's name and description. Tools that match more words come first, and ties keep the Agent's tool order.
- It returns up to 5 tools, each as one JSON line with the name, description, and parameters JSON schema the model would get.
- With no match it returns `No tools match "<query>". Try other words.`

The result is plain text with no artifact, because the Playground shows a tool's artifact instead of its text when one is set. On every model call the middleware reads the found names back from the JSON lines of the `search_tools` results in the run's messages, so found tools stay loaded for the rest of the run, also after a HITL resume or a retried attempt rebuilds the agent.

## What stays the same

Every tool stays registered with `create_agent`. Only `request.tools` and the system prompt change per call. A model that calls a deferred tool without searching for it still runs that tool. The catalog's per-call permission check still applies to every catalog tool. `search_tools` isn't bound to a component, so the check doesn't apply to it, as it doesn't to the built-ins.

## Known limits

- Each search is one more model call, which counts toward Max Iterations.
- Matching is plain substring matching. It doesn't rank by meaning.

## Tests

- `src/lfx/tests/unit/components/models_and_agents/agent_helpers/test_tool_search_middleware.py`
- `src/lfx/tests/unit/components/models_and_agents/agent_helpers/test_tool_catalog.py::test_should_carry_the_row_searchable_flag_on_each_tool`
