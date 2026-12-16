import { customDownloadFlow } from "@/customization/utils/custom-reactFlowUtils";
import type { FlowType } from "@/types/flow";
import { parseContentDispositionFilename } from "@/utils/parse-content-disposition-filename";
import { removeFileNameFromComponents } from "@/utils/reactflowUtils";
import type { useMutationFunctionType } from "../../../../types/api";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import { UseRequestProcessor } from "../../services/request-processor";

interface DownloadFlowsQueryParams {
  ids: string[];
}

export const useGetDownloadFlows: useMutationFunctionType<
  undefined,
  DownloadFlowsQueryParams
> = (options) => {
  const { mutate } = UseRequestProcessor();

  const getDownloadFlowsFn = async (params) => {
    if (!params) return;
    // The server strips secrets on this endpoint: one id returns the flow as
    // JSON, several return a zip. The axios client refreshes an expired
    // session and replays; responseType blob keeps zip bytes intact.
    const response = await api.post<Blob>(
      getURL("FLOWS", { mode: "download/" }),
      params.ids,
      {
        responseType: "blob",
        headers: { Accept: "application/json, application/x-zip-compressed" },
      },
    );
    const contentType = response.headers?.["content-type"];
    const blob = response.data;

    if (
      typeof contentType === "string" &&
      contentType.includes("application/json")
    ) {
      const flow: FlowType = JSON.parse(await blob.text());
      // Uploaded file paths are server-local; the old client export cleared them too.
      if (flow.data) removeFileNameFromComponents(flow);
      customDownloadFlow(
        flow,
        JSON.stringify(flow, null, 2),
        flow.name?.trim() || "flow",
      );
      return {};
    }

    const url = URL.createObjectURL(blob);

    const disposition = response.headers?.["content-disposition"];
    const filename = parseContentDispositionFilename(
      typeof disposition === "string" ? disposition : null,
      "flows.zip",
    );

    const link = document.createElement("a");
    link.href = url;
    link.setAttribute("download", filename);
    document.body.appendChild(link);
    link.click();
    document.body.removeChild(link);

    URL.revokeObjectURL(url);
    return {};
  };

  const queryResult = mutate(
    ["useGetDownloadFlowsV2"],
    getDownloadFlowsFn,
    options,
  );

  return queryResult;
};
