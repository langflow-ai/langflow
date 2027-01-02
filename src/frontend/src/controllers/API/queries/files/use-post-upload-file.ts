import type { UseMutationResult } from "@tanstack/react-query";
import type { AxiosError } from "axios";
import type { useMutationFunctionType } from "@/types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

interface IPostUploadFile {
  file: File;
  id: string;
  // A shareable-playground visitor may not own the flow, so the upload takes the route for public flows.
  isPublic?: boolean;
}

interface PostUploadFileResponse {
  flowId: string;
  file_path: string;
}

export const usePostUploadFile: useMutationFunctionType<
  undefined,
  IPostUploadFile,
  PostUploadFileResponse
> = (options?) => {
  const { mutate } = UseRequestProcessor();

  const postUploadFileFn = async (
    payload: IPostUploadFile,
  ): Promise<PostUploadFileResponse> => {
    const formData = new FormData();
    formData.append("file", payload.file);

    const route = payload.isPublic ? "public/upload" : "upload";
    const response = await api.post<PostUploadFileResponse>(
      `${getURL("FILES")}/${route}/${payload.id}`,
      formData,
    );

    return response.data;
  };

  const mutation: UseMutationResult<
    PostUploadFileResponse,
    AxiosError,
    IPostUploadFile
  > = mutate(["usePostUploadFile"], postUploadFileFn, options);

  return mutation;
};
