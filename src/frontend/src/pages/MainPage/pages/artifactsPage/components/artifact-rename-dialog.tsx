import { useEffect, useId, useState } from "react";
import { useTranslation } from "react-i18next";
import type { PlaygroundArtifactInfo } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import { Input } from "@/components/ui/input";
import { Label } from "@/components/ui/label";
import BaseModal from "@/modals/baseModal";

interface ArtifactRenameDialogProps {
  artifact: PlaygroundArtifactInfo | null;
  isRenaming: boolean;
  onCancel: () => void;
  onSubmit: (title: string) => void;
}

/**
 * Renames one artifact. `BaseModal` brings the focus trap, the labelled close
 * and Escape handling with it, so this only owns the draft title.
 */
export const ArtifactRenameDialog = ({
  artifact,
  isRenaming,
  onCancel,
  onSubmit,
}: ArtifactRenameDialogProps) => {
  const { t } = useTranslation();
  const inputId = useId();
  const [title, setTitle] = useState("");

  useEffect(() => {
    setTitle(artifact?.title ?? "");
  }, [artifact]);

  if (artifact === null) return null;

  const trimmed = title.trim();
  const submit = () => {
    if (trimmed !== "") onSubmit(trimmed);
  };

  return (
    <BaseModal
      open
      setOpen={(open) => {
        if (!open) onCancel();
      }}
      size="x-small"
      // Enter in the field submits through the modal's form; the button has
      // its own handler so it does not depend on form submission.
      onSubmit={submit}
    >
      <BaseModal.Header description={t("artifacts.renameDescription")}>
        <span className="text-base font-semibold">
          {t("artifacts.renameTitle")}
        </span>
      </BaseModal.Header>
      <BaseModal.Content>
        <div className="flex flex-col gap-2">
          <Label htmlFor={inputId}>{t("artifacts.renameFieldLabel")}</Label>
          <Input
            id={inputId}
            autoFocus
            value={title}
            data-testid="artifact-rename-input"
            onChange={(event) => setTitle(event.target.value)}
          />
        </div>
      </BaseModal.Content>
      <BaseModal.Footer
        submit={{
          label: t("artifacts.renameSubmit"),
          onClick: submit,
          loading: isRenaming,
          disabled: trimmed === "",
          dataTestId: "artifact-rename-submit",
        }}
      />
    </BaseModal>
  );
};
