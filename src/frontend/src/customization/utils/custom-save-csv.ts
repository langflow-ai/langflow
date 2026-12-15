// A desktop distribution can save through a native Save dialog instead.
export async function customSaveCsv(
  csv: ArrayBuffer,
  filename: string,
): Promise<void> {
  const objectUrl = window.URL.createObjectURL(
    new Blob([csv], { type: "text/csv" }),
  );
  const link = document.createElement("a");
  link.href = objectUrl;
  link.setAttribute("download", filename);
  document.body.appendChild(link);
  link.click();
  link.remove();
  window.URL.revokeObjectURL(objectUrl);
}
