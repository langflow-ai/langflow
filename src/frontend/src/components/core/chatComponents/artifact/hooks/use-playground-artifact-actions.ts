import { useCallback, useState } from "react";
import { useTranslation } from "react-i18next";
import { usePostUploadFileV2 } from "@/controllers/API/queries/file-management";
import useAlertStore from "@/stores/alertStore";
import type { PlaygroundArtifactKind } from "@/types/chat";
import { asArtifactDocument } from "../build-artifact-srcdoc";
import { inlineArtifactLibs } from "../inline-artifact-libs";
import {
  PLAYGROUND_ARTIFACT_FRAMED_KINDS,
  PLAYGROUND_ARTIFACT_KIND_MIME,
  playgroundArtifactExtension,
} from "../playground-artifact.constants";

export interface PlaygroundArtifactActionsInput {
  artifactKey: string;
  kind: PlaygroundArtifactKind;
  language?: string;
  version: number;
  content: string | undefined;
}

export interface PlaygroundArtifactActions {
  fileName: string;
  isCopied: boolean;
  isSaving: boolean;
  copy: () => Promise<void>;
  download: () => Promise<void>;
  saveToFiles: () => Promise<void>;
}

const COPIED_RESET_MS = 2000;

const triggerDownload = (blob: Blob, fileName: string): void => {
  const url = URL.createObjectURL(blob);
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  // Appended like every other download site in the app: a detached anchor's
  // click is a no-op in some browsers.
  document.body.appendChild(link);
  try {
    link.click();
  } finally {
    link.remove();
    URL.revokeObjectURL(url);
  }
};

/**
 * Copy, download and save-to-files for the artifact version on screen.
 *
 * A framed artifact is downloaded with its bundled libraries inlined, so the
 * saved file renders from the filesystem with no network.
 */
export function usePlaygroundArtifactActions({
  artifactKey,
  kind,
  language,
  version,
  content,
}: PlaygroundArtifactActionsInput): PlaygroundArtifactActions {
  const { t } = useTranslation();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const { mutateAsync: uploadFile } = usePostUploadFileV2();
  const [isCopied, setIsCopied] = useState(false);
  const [isSaving, setIsSaving] = useState(false);

  const extension = playgroundArtifactExtension(kind, language);
  const fileName = `${artifactKey}-v${version}.${extension}`;

  /** The exact bytes a download or a save should contain. */
  const buildFile = useCallback(async (): Promise<string> => {
    if (content === undefined) throw new Error("No artifact content loaded");
    if (!PLAYGROUND_ARTIFACT_FRAMED_KINDS.includes(kind)) return content;
    return inlineArtifactLibs(
      asArtifactDocument(content, kind),
      window.location.origin,
    );
  }, [content, kind]);

  const copy = useCallback(async () => {
    if (content === undefined) return;
    try {
      await navigator.clipboard.writeText(content);
      setIsCopied(true);
      setTimeout(() => setIsCopied(false), COPIED_RESET_MS);
    } catch (error) {
      console.error("Artifact copy failed:", error);
      setErrorData({ title: t("playgroundArtifact.copyFailed") });
    }
  }, [content, setErrorData, t]);

  const download = useCallback(async () => {
    try {
      const file = await buildFile();
      triggerDownload(
        new Blob([file], { type: PLAYGROUND_ARTIFACT_KIND_MIME[kind] }),
        fileName,
      );
    } catch (error) {
      // The toast cannot name the cause without leaking internals, so the
      // console is the only place a failed download leaves evidence.
      console.error("Artifact download failed:", error);
      setErrorData({ title: t("playgroundArtifact.downloadFailed") });
    }
  }, [buildFile, fileName, kind, setErrorData, t]);

  const saveToFiles = useCallback(async () => {
    setIsSaving(true);
    try {
      const file = await buildFile();
      await uploadFile({
        file: new File([file], fileName, {
          type: PLAYGROUND_ARTIFACT_KIND_MIME[kind],
        }),
      });
      setSuccessData({ title: t("playgroundArtifact.saved") });
    } catch (error) {
      console.error("Artifact save to Files failed:", error);
      setErrorData({ title: t("playgroundArtifact.saveFailed") });
    } finally {
      setIsSaving(false);
    }
  }, [buildFile, fileName, kind, setErrorData, setSuccessData, t, uploadFile]);

  return { fileName, isCopied, isSaving, copy, download, saveToFiles };
}
