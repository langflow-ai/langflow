import BaseModal from "@/modals/baseModal";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { PlaygroundArtifactPanel } from "./playground-artifact-panel";

/**
 * The standalone playground and the artifacts gallery have no column to dock
 * an artifact beside, so the same viewer body is shown over the page instead.
 *
 * `size="large"` rather than `large-h-full`: the `-h-full` sizes leave the
 * height to the caller, which left this dialog shrink-wrapped to its content
 * (~280px) and clipped the artifact frame mid-render. The panel fills the
 * height it is given, so the dialog has to ask for one.
 */
export function PlaygroundArtifactDialog() {
  const openArtifact = usePlaygroundStore((state) => state.openArtifact);
  const closeArtifact = usePlaygroundStore((state) => state.closeArtifact);

  if (openArtifact === null) return null;

  return (
    <BaseModal
      open
      setOpen={(open) => {
        if (!open) closeArtifact();
      }}
      size="large"
    >
      <BaseModal.Content overflowHidden className="min-w-0 p-0">
        <PlaygroundArtifactPanel hideClose />
      </BaseModal.Content>
    </BaseModal>
  );
}
