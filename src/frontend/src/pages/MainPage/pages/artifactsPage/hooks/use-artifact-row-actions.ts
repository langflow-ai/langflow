import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import type { PlaygroundArtifactInfo } from "@/components/core/chatComponents/artifact/playground-artifact.types";
import {
  useDeletePlaygroundArtifact,
  usePatchPlaygroundArtifact,
} from "@/controllers/API/queries/artifacts";
import useAlertStore from "@/stores/alertStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { extractApiErrorMessages } from "@/utils/apiError";

export interface ArtifactRowActions {
  renameTarget: PlaygroundArtifactInfo | null;
  deleteTarget: PlaygroundArtifactInfo | null;
  isRenaming: boolean;
  isDeleting: boolean;
  open: (artifact: PlaygroundArtifactInfo) => void;
  requestRename: (artifact: PlaygroundArtifactInfo) => void;
  cancelRename: () => void;
  submitRename: (title: string) => void;
  requestDelete: (artifact: PlaygroundArtifactInfo) => void;
  cancelDelete: () => void;
  confirmDelete: () => void;
}

/**
 * Opening the viewer, renaming and deleting one row.
 *
 * Opening means handing the artifact to `playgroundStore`, which is where the
 * existing viewer reads it from — the gallery shows the same panel the chat
 * does, at the latest version, with its own version stepper.
 *
 * Both destructive paths keep their target in state rather than acting on the
 * row directly: the delete only runs once the confirmation dialog says so, and
 * cancelling it must leave the artifact alone.
 */
export const useArtifactRowActions = (): ArtifactRowActions => {
  const { t } = useTranslation();
  const setOpenArtifact = usePlaygroundStore((state) => state.setOpenArtifact);
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const setErrorData = useAlertStore((state) => state.setErrorData);

  const [renameTarget, setRenameTarget] =
    useState<PlaygroundArtifactInfo | null>(null);
  const [deleteTarget, setDeleteTarget] =
    useState<PlaygroundArtifactInfo | null>(null);

  const { mutate: renameArtifact, isPending: isRenaming } =
    usePatchPlaygroundArtifact();
  const { mutate: deleteArtifact, isPending: isDeleting } =
    useDeletePlaygroundArtifact();

  const open = useCallback(
    (artifact: PlaygroundArtifactInfo) => {
      setOpenArtifact({
        type: "artifact",
        artifact_id: artifact.id,
        artifact_key: artifact.key,
        version: artifact.latest_version,
        kind: artifact.kind,
        language: artifact.language ?? undefined,
        title: artifact.title,
        // The list response carries no size; the viewer reads the real one off
        // the version it fetches.
        size_bytes: 0,
      });
    },
    [setOpenArtifact],
  );

  const submitRename = useCallback(
    (title: string) => {
      if (renameTarget === null) return;
      renameArtifact(
        { artifactId: renameTarget.id, title },
        {
          onSuccess: () => {
            setRenameTarget(null);
            setSuccessData({ title: t("artifacts.renamed") });
          },
          onError: (error) => {
            setErrorData({
              title: t("artifacts.renameFailed"),
              list: extractApiErrorMessages(error),
            });
          },
        },
      );
    },
    [renameTarget, renameArtifact, setSuccessData, setErrorData, t],
  );

  const confirmDelete = useCallback(() => {
    if (deleteTarget === null) return;
    deleteArtifact(
      { artifactId: deleteTarget.id },
      {
        onSuccess: () => {
          setDeleteTarget(null);
          setSuccessData({ title: t("artifacts.deleted") });
        },
        onError: (error) => {
          setErrorData({
            title: t("artifacts.deleteFailed"),
            list: extractApiErrorMessages(error),
          });
        },
      },
    );
  }, [deleteTarget, deleteArtifact, setSuccessData, setErrorData, t]);

  return {
    renameTarget,
    deleteTarget,
    isRenaming,
    isDeleting,
    open,
    requestRename: setRenameTarget,
    cancelRename: () => setRenameTarget(null),
    submitRename,
    requestDelete: setDeleteTarget,
    cancelDelete: () => setDeleteTarget(null),
    confirmDelete,
  };
};
