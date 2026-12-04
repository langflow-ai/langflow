import useMultiplayerStore from "@/stores/multiplayerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";

export function useLiveHighlight(
  type: "node" | "edge",
  id: string,
  field?: string,
) {
  const previewing = useVersionPreviewStore(
    (state) => state.previewLabel !== null,
  );
  return useMultiplayerStore((state) => {
    if (previewing || !state.activity) return undefined;
    if (field) return state.activity.fields.get(id)?.get(field)?.actor;
    return state.activity[type === "node" ? "nodes" : "edges"].get(id)?.actor;
  });
}
