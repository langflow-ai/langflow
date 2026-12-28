import { create } from "zustand";

type Preview = { run: symbol; text: string };

export const useJsonPreviews = create<ReadonlyMap<string, Preview>>(
  () => new Map(),
);

function isPartial(properties: unknown) {
  return (
    properties !== null &&
    typeof properties === "object" &&
    "state" in properties &&
    properties.state === "partial"
  );
}

export function createRunJsonPreviews() {
  const run = Symbol();
  return {
    update(eventType: string, data: unknown) {
      if (!data || typeof data !== "object" || !("id" in data)) return;
      const { id } = data;
      if (typeof id !== "string" || !id) return;

      if (eventType === "token") {
        if (
          !("json_preview" in data) ||
          typeof data.json_preview !== "string"
        ) {
          return;
        }
        if (data.json_preview) {
          const next = new Map(useJsonPreviews.getState());
          next.set(id, { run, text: data.json_preview });
          useJsonPreviews.setState(next, true);
          return;
        }
      } else if (eventType === "add_message") {
        if ("properties" in data && isPartial(data.properties)) return;
      } else if (eventType !== "remove_message" && eventType !== "error") {
        return;
      }
      const current = useJsonPreviews.getState();
      if (current.get(id)?.run !== run) return;
      const next = new Map(current);
      next.delete(id);
      useJsonPreviews.setState(next, true);
    },
    clear() {
      const current = useJsonPreviews.getState();
      if (!current.size) return;
      const next = new Map(current);
      for (const [id, preview] of current) {
        if (preview.run === run) next.delete(id);
      }
      if (next.size !== current.size) useJsonPreviews.setState(next, true);
    },
  };
}
