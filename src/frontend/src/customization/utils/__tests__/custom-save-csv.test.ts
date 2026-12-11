import { customSaveCsv } from "../custom-save-csv";

describe("customSaveCsv", () => {
  let downloaded: { name: string | null; href: string } | null;

  beforeEach(() => {
    downloaded = null;
    window.URL.createObjectURL = jest.fn(() => "blob:mock");
    window.URL.revokeObjectURL = jest.fn();
    jest
      .spyOn(HTMLAnchorElement.prototype, "click")
      .mockImplementation(function (this: HTMLAnchorElement) {
        downloaded = { name: this.getAttribute("download"), href: this.href };
      });
  });

  afterEach(() => {
    jest.restoreAllMocks();
  });

  it("should_download_the_csv_under_the_given_name_when_called", async () => {
    await customSaveCsv(new TextEncoder().encode("a,b\r\n").buffer, "run.csv");

    expect(downloaded).toEqual({ name: "run.csv", href: "blob:mock" });
  });

  it("should_release_the_object_url_and_the_link_when_the_download_starts", async () => {
    await customSaveCsv(new TextEncoder().encode("a,b\r\n").buffer, "run.csv");

    expect(window.URL.revokeObjectURL).toHaveBeenCalledWith("blob:mock");
    expect(document.querySelector("a[download]")).toBeNull();
  });
});
