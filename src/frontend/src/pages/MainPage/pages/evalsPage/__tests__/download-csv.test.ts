import { downloadCsv } from "../utils/download-csv";

const mockGet = jest.fn();
const mockSaveCsv = jest.fn();

jest.mock("@/controllers/API/api", () => ({
  api: { get: (...args: unknown[]) => mockGet(...args) },
}));
jest.mock("@/customization/utils/custom-save-csv", () => ({
  customSaveCsv: (...args: unknown[]) => mockSaveCsv(...args),
}));

const CSV = new TextEncoder().encode("input,expected_output\r\n").buffer;

describe("downloadCsv", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockSaveCsv.mockResolvedValue(undefined);
  });

  it("should_save_under_the_server_name_when_the_header_is_readable", async () => {
    mockGet.mockResolvedValue({
      data: CSV,
      headers: {
        "content-disposition": 'attachment; filename="evaluation-run-r1.csv"',
      },
    });

    await downloadCsv("/api/v1/evaluation-runs/r1/export", "fallback.csv");

    expect(mockSaveCsv).toHaveBeenCalledWith(CSV, "evaluation-run-r1.csv");
  });

  it("should_save_under_the_fallback_name_when_the_header_is_not_readable", async () => {
    mockGet.mockResolvedValue({ data: CSV, headers: {} });

    await downloadCsv(
      "/api/v1/evaluation-runs/r1/export",
      "evaluation-run-r1.csv",
    );

    expect(mockSaveCsv).toHaveBeenCalledWith(CSV, "evaluation-run-r1.csv");
  });

  it("should_request_the_csv_as_bytes", async () => {
    mockGet.mockResolvedValue({ data: CSV, headers: {} });

    await downloadCsv("/api/v1/datasets/d1/export", "dataset.csv");

    expect(mockGet).toHaveBeenCalledWith("/api/v1/datasets/d1/export", {
      responseType: "arraybuffer",
    });
  });
});
