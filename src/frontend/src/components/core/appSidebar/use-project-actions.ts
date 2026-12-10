import { useTranslation } from "react-i18next";
import {
  useDeleteFolders,
  usePatchFolders,
  usePostFolders,
  usePostUploadFolders,
} from "@/controllers/API/queries/folders";
import { useGetDownloadFolders } from "@/controllers/API/queries/folders/use-get-download-folders";
import { track } from "@/customization/utils/analytics";
import { customGetDownloadFolderBlob } from "@/customization/utils/custom-get-download-folders";
import { createFileUpload } from "@/helpers/create-file-upload";
import { getObjectsFromFilelist } from "@/helpers/get-objects-from-filelist";
import useUploadFlow from "@/hooks/flows/use-upload-flow";
import type { FolderType } from "@/pages/MainPage/entities";
import useAlertStore from "@/stores/alertStore";
import { extractApiErrorMessages } from "@/utils/apiError";

const errorText = (error: unknown) =>
  error instanceof Error ? error.message : String(error);

/**
 * Project actions for the app sidebar: create, rename, download, delete and
 * import. Same endpoints and messages as the former project sidebar, gathered
 * in one hook so the sidebar component stays presentational.
 */
export function useProjectActions({
  onCreated,
}: {
  onCreated?: (folderId: string) => void;
}) {
  const { t } = useTranslation();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const uploadFlow = useUploadFlow();
  const { mutate: addFolder, isPending: isCreating } = usePostFolders();
  const { mutate: updateFolder } = usePatchFolders();
  const { mutate: deleteFolder } = useDeleteFolders();
  const { mutate: uploadFolder } = usePostUploadFolders();
  const { mutate: downloadFolder } = useGetDownloadFolders({});

  const create = () =>
    addFolder(
      { data: { name: "New Project", parent_id: null, description: "" } },
      {
        onSuccess: (folder) => {
          track("Create New Project");
          onCreated?.(folder.id);
        },
        onError: (error) =>
          setErrorData({
            title: t("sidebar.projectCreateError"),
            list: extractApiErrorMessages(error),
          }),
      },
    );

  const rename = (folder: FolderType, name: string) => {
    const trimmed = name.trim();
    if (!trimmed || trimmed === folder.name) return;
    updateFolder(
      {
        folderId: folder.id!,
        // Renaming an existing project must not send membership lists:
        // the API rejects flows_list/components_list on an update.
        data: {
          id: folder.id,
          name: trimmed,
          description: folder.description ?? "",
          parent_id: folder.parent_id ?? null,
          flows: [],
          components: [],
        },
      },
      {
        onError: (error) =>
          setErrorData({
            title: t("sidebar.projectCreateError"),
            list: extractApiErrorMessages(error),
          }),
      },
    );
  };

  const download = (folder: FolderType) =>
    downloadFolder(
      { folderId: folder.id! },
      {
        onSuccess: (response) =>
          customGetDownloadFolderBlob(
            response,
            folder.id!,
            folder.name,
            setSuccessData,
          ),
        onError: () => setErrorData({ title: t("sidebar.downloadError") }),
      },
    );

  const remove = (folder: FolderType, onDone?: () => void) =>
    deleteFolder(
      { folder_id: folder.id! },
      {
        onSuccess: () => {
          setSuccessData({ title: t("project.deletedSuccessfully") });
          onDone?.();
        },
        onError: () => setErrorData({ title: t("project.errorDeleting") }),
      },
    );

  /** Import flow JSONs into the current project, or whole project archives. */
  const importFiles = () =>
    createFileUpload().then(async (files: File[]) => {
      if (!files?.length) return;
      try {
        const objects = await getObjectsFromFilelist<{
          data?: { nodes?: unknown };
        }>(files);
        if (objects.every((item) => item.data?.nodes)) {
          await uploadFlow({ files });
          setSuccessData({ title: t("sidebar.uploadSuccess") });
          return;
        }
        for (const file of files) {
          const formData = new FormData();
          formData.append("file", file);
          uploadFolder(
            { formData },
            {
              onSuccess: () =>
                setSuccessData({ title: t("sidebar.projectUploadSuccess") }),
              onError: (error) =>
                setErrorData({
                  title: t("sidebar.projectUploadError"),
                  list: [
                    (error as { response?: { data?: { detail?: string } } })
                      ?.response?.data?.detail ?? errorText(error),
                  ],
                }),
            },
          );
        }
      } catch (error) {
        setErrorData({ title: t("errors.upload"), list: [errorText(error)] });
      }
    });

  return { create, rename, download, remove, importFiles, isCreating };
}
