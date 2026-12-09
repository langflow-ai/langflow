import { ENABLE_INSPECTION_PANEL } from "@/customization/feature-flags";
import useFlowStore from "@/stores/flowStore";
import { useRunInspectionStore } from "@/stores/runInspectionStore";

/**
 * Selects the **Run data** tab and shows the inspection panel for this
 * session. The stored panel preference stays as the builder set it.
 */
export function showRunDataPanel(): void {
  useRunInspectionStore.getState().setPanelTab("runData");
  if (ENABLE_INSPECTION_PANEL) {
    useFlowStore.setState({ inspectionPanelVisible: true });
  }
}
