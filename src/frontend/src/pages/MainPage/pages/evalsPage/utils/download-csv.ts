import { api } from "@/controllers/API/api";
import { customSaveCsv } from "@/customization/utils/custom-save-csv";
import { parseContentDispositionFilename } from "@/utils/parse-content-disposition-filename";

export async function downloadCsv(url: string, fallbackName: string) {
  const response = await api.get<ArrayBuffer>(url, {
    responseType: "arraybuffer",
  });
  const header = response.headers?.["content-disposition"];
  const filename = parseContentDispositionFilename(
    typeof header === "string" ? header : null,
    fallbackName,
  );
  await customSaveCsv(response.data, filename);
}
