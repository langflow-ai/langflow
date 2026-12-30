/** The GPT-Live data channel events the assistant reads. Any other event is ignored. */
export type LiveEvent =
  | { type: "session.started" }
  | { type: "session.closed"; reason?: string }
  | { type: "session.paused" }
  | { type: "session.resumed" }
  | { type: "session.input_transcript.delta"; delta: string }
  | { type: "session.output_transcript.delta"; delta: string }
  | { type: "session.delegation.created"; delegation: { id: string } }
  | {
      type: "response.event";
      delegation_id?: string | null;
      event: BackendEvent;
    }
  | { type: "error"; error?: { code?: string; message?: string } };

export type FunctionCall = {
  type: "function_call";
  call_id: string;
  name: string;
  arguments: string;
};

export type BackendEvent =
  | { type: "response.created"; response?: { id: string } }
  | {
      type: "response.output_item.done";
      item: FunctionCall | { type: "message" | "reasoning" };
    }
  | {
      type: "response.completed" | "response.failed" | "response.incomplete";
      response?: { id: string };
    };

export type LiveCommand =
  | { type: "session.close" }
  | { type: "response.create" }
  | {
      type:
        | "session.thinking.append"
        | "session.commentary.append"
        | "session.instructions.append";
      delegation_id: string | null;
      content: string;
    }
  | {
      type: "response.item.create";
      item:
        | { type: "function_call_output"; call_id: string; output: string }
        | {
            type: "message";
            role: "user";
            content: { type: "input_text"; text: string }[];
          };
    };

export function parseLiveEvent(raw: unknown): LiveEvent | null {
  if (typeof raw !== "string") return null;
  try {
    const event: unknown = JSON.parse(raw);
    return event && typeof event === "object" && "type" in event
      ? (event as LiveEvent)
      : null;
  } catch {
    return null;
  }
}
