import { getURL } from "@/controllers/API/helpers/constants";

/**
 * Both backends this page talks to stream one JSON object per blank-line
 * separated block: `/run/session` writes the bare JSON, the assistant's SSE
 * route prefixes it with `data: `. One splitter handles both.
 */
export function splitStreamBuffer(buffer: string): {
  events: Record<string, unknown>[];
  rest: string;
} {
  const blocks = buffer.split("\n\n");
  const rest = blocks.pop() ?? "";
  const events: Record<string, unknown>[] = [];
  for (const block of blocks) {
    const payload = block
      .split("\n")
      .map((line) => (line.startsWith("data: ") ? line.slice(6) : line))
      .join("")
      .trim();
    if (!payload) continue;
    try {
      const parsed = JSON.parse(payload);
      if (parsed && typeof parsed === "object") events.push(parsed);
    } catch {
      // A malformed block is skipped rather than aborting the whole reply.
    }
  }
  return { events, rest };
}

async function consumeStream(
  response: Response,
  onEvent: (event: Record<string, unknown>) => void,
): Promise<void> {
  if (!response.body) return;
  const reader = response.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";
  for (;;) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });
    const { events, rest } = splitStreamBuffer(buffer);
    buffer = rest;
    events.forEach(onEvent);
  }
  const { events } = splitStreamBuffer(`${buffer}\n\n`);
  events.forEach(onEvent);
}

async function readError(response: Response): Promise<string> {
  const text = await response.text();
  try {
    const json = JSON.parse(text);
    const detail = json.detail ?? json.message;
    return typeof detail === "string" ? detail : JSON.stringify(detail);
  } catch {
    return text || `Request failed (${response.status})`;
  }
}

/** Pull the reply text out of a non-streamed RunResponse (the `end` payload). */
export function extractResultText(result: unknown): string | undefined {
  const outputs = (result as { outputs?: unknown[] } | undefined)?.outputs;
  if (!Array.isArray(outputs)) return undefined;
  for (const runOutput of outputs) {
    const inner = (runOutput as { outputs?: unknown[] })?.outputs;
    if (!Array.isArray(inner)) continue;
    for (const output of inner) {
      const message = (output as { results?: { message?: { text?: unknown } } })
        ?.results?.message;
      if (typeof message?.text === "string" && message.text) {
        return message.text;
      }
    }
  }
  return undefined;
}

export interface AgentRunCallbacks {
  /** Fired with the full reply text so far (tokens accumulate). */
  onText: (text: string) => void;
  onError: (message: string) => void;
}

export async function runAgent(
  {
    agentId,
    sessionId,
    input,
  }: { agentId: string; sessionId: string; input: string },
  callbacks: AgentRunCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(
    `${getURL("RUN_SESSION")}/${agentId}?stream=true`,
    {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      credentials: "include",
      signal,
      body: JSON.stringify({
        input_value: input,
        input_type: "chat",
        output_type: "chat",
        session_id: sessionId,
      }),
    },
  );
  if (!response.ok) {
    callbacks.onError(await readError(response));
    return;
  }

  let text = "";
  await consumeStream(response, (event) => {
    const data = (event.data ?? {}) as Record<string, unknown>;
    switch (event.event) {
      case "token":
        if (typeof data.chunk === "string") {
          text += data.chunk;
          callbacks.onText(text);
        }
        break;
      case "add_message":
        // The final machine message carries the complete text; it supersedes
        // whatever tokens arrived (or stands alone for non-streaming models).
        if (
          data.sender === "Machine" &&
          typeof data.text === "string" &&
          data.text
        ) {
          text = data.text;
          callbacks.onText(text);
        }
        break;
      case "end": {
        const resultText = extractResultText(data.result);
        if (!text && resultText) {
          text = resultText;
          callbacks.onText(text);
        }
        break;
      }
      case "error":
        callbacks.onError(
          typeof data.error === "string"
            ? data.error
            : typeof data.text === "string"
              ? data.text
              : "The agent failed to answer.",
        );
        break;
    }
  });
}

export interface CreatorResult {
  flow_id?: string;
  result?: string;
  flow_changed?: boolean;
  session_id?: string;
}

export interface CreatorCallbacks {
  onProgress: (message: string) => void;
  onComplete: (result: CreatorResult) => void;
  onError: (message: string) => void;
}

/**
 * Drive the Langflow Assistant headlessly: the same route the MCP
 * `run_assistant` tool uses, so edits are persisted to the flow instead of
 * being proposed on a canvas.
 */
export async function runAgentCreator(
  {
    instruction,
    flowId,
    sessionId,
  }: { instruction: string; flowId?: string; sessionId?: string },
  callbacks: CreatorCallbacks,
  signal?: AbortSignal,
): Promise<void> {
  const response = await fetch(getURL("AGENTIC_ASSIST_RUN"), {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      Accept: "text/event-stream",
    },
    credentials: "include",
    signal,
    body: JSON.stringify({
      instruction,
      flow_id: flowId,
      session_id: sessionId,
    }),
  });
  if (!response.ok) {
    callbacks.onError(await readError(response));
    return;
  }
  await consumeStream(response, (event) => {
    switch (event.event) {
      case "progress":
        if (typeof event.message === "string" && event.message) {
          callbacks.onProgress(event.message);
        } else if (typeof event.step === "string") {
          callbacks.onProgress(event.step);
        }
        break;
      case "complete":
        callbacks.onComplete((event.data ?? {}) as CreatorResult);
        break;
      case "error":
        callbacks.onError(
          typeof event.message === "string"
            ? event.message
            : "The assistant failed.",
        );
        break;
    }
  });
}
