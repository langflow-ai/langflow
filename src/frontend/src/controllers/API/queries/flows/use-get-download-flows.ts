import { customDownloadFlow } from "@/customization/utils/custom-reactFlowUtils";
import { getFetchCredentials } from "@/customization/utils/get-fetch-credentials";
import type { FlowType } from "@/types/flow";
import { parseContentDispositionFilename } from "@/utils/parse-content-disposition-filename";
import type { useMutationFunctionType } from "../../../../types/api";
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
    // JSON, several return a zip. fetch, because axios can corrupt blob data.
    const response = await fetch(`${getURL("FLOWS", { mode: "download/" })}`, {
      method: "POST",
      body: JSON.stringify(params.ids),
      headers: {
        "Content-Type": "application/json",
        Accept: "application/json, application/x-zip-compressed",
      },
      credentials: getFetchCredentials(),
    });
    if (!response.ok) {
      throw new Error(`Failed to download flows: ${response.statusText}`);
    }

    if (response.headers.get("Content-Type")?.includes("application/json")) {
      const flow: FlowType = await response.json();
      customDownloadFlow(
        flow,
        JSON.stringify(flow, null, 2),
        flow.name?.trim() || "flow",
      );
      return {};
    }

    const blob = await response.blob();
    const url = URL.createObjectURL(blob);

    const filename = parseContentDispositionFilename(
      response.headers.get("Content-Disposition"),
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
