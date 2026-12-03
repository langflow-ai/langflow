import { act, renderHook } from "@testing-library/react";
import {
  applyFetchRequestHeaders,
  type FetchRequestInit,
} from "@/controllers/API/api";
import { usePlaygroundArtifactActions } from "../hooks/use-playground-artifact-actions";

const uploadFile = jest.fn().mockResolvedValue({ id: "file-1" });
const setErrorData = jest.fn();
const setSuccessData = jest.fn();

jest.mock("@/controllers/API/queries/file-management", () => ({
  usePostUploadFileV2: () => ({ mutateAsync: uploadFile }),
}));
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  // biome-ignore lint/suspicious/noExplicitAny: test selector stub
  default: (selector: any) => selector({ setErrorData, setSuccessData }),
}));

const CHART_DOC =
  '<html><head></head><body><canvas id="c"></canvas><script src="artifact-lib:chartjs"></script></body></html>';

/** jsdom's Blob has no text(); FileReader is the way to read one. */
const readBlob = (blob: Blob): Promise<string> =>
  new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsText(blob);
  });

let anchors: HTMLAnchorElement[] = [];
let clickedWhileConnected: boolean[] = [];
let writeText: jest.Mock;
let consoleError: jest.SpyInstance;

/**
 * A stubbed `fetch` that still runs the app's real request interceptor, so a
 * call this hook makes in a way the interceptor cannot handle — `fetch(url)`
 * with no init, say — fails here as it does in the browser.
 */
const interceptedFetch = (response: unknown) =>
  jest.fn((url: string, config?: FetchRequestInit) => {
    applyFetchRequestHeaders(url, config, { "Accept-Language": "en-US" });
    return Promise.resolve(response);
  }) as unknown as jest.Mock;

beforeEach(() => {
  jest.clearAllMocks();
  anchors = [];
  clickedWhileConnected = [];
  writeText = jest.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, "clipboard", {
    value: { writeText },
    configurable: true,
  });
  URL.createObjectURL = jest.fn(() => "blob:artifact");
  URL.revokeObjectURL = jest.fn();
  const createElement = document.createElement.bind(document);
  jest
    .spyOn(document, "createElement")
    .mockImplementation((tag: string, options?: ElementCreationOptions) => {
      const element = createElement(tag, options);
      if (tag === "a") {
        const anchor = element as HTMLAnchorElement;
        anchor.click = jest.fn(() => {
          clickedWhileConnected.push(anchor.isConnected);
        });
        anchors.push(anchor);
      }
      return element;
    });
  consoleError = jest.spyOn(console, "error").mockImplementation(() => {});
  global.fetch = interceptedFetch({
    ok: true,
    text: async () => "CHART_LIB_SOURCE",
  }) as unknown as typeof fetch;
});

afterEach(() => {
  jest.restoreAllMocks();
});

const setup = (
  overrides: Partial<Parameters<typeof usePlaygroundArtifactActions>[0]> = {},
) =>
  renderHook(() =>
    usePlaygroundArtifactActions({
      artifactKey: "sales-report",
      kind: "html",
      version: 2,
      content: CHART_DOC,
      ...overrides,
    }),
  );

describe("usePlaygroundArtifactActions", () => {
  it("names the download {key}-v{n}.{ext}", () => {
    expect(setup().result.current.fileName).toBe("sales-report-v2.html");
  });

  it("derives the extension of a code artifact from its language", () => {
    const { result } = setup({
      kind: "code",
      language: "python",
      content: "print('hi')",
    });

    expect(result.current.fileName).toBe("sales-report-v2.py");
  });

  it("falls back to .txt for a language it does not know", () => {
    const { result } = setup({
      kind: "code",
      language: "brainfuck",
      content: "+++",
    });

    expect(result.current.fileName).toBe("sales-report-v2.txt");
  });

  it("names a wrapped mermaid download for the document it is", async () => {
    // The file written is a full HTML document with the Mermaid library
    // inlined, so ".mmd"/"text/plain" named a diagram source the bytes are
    // not: double-clicking it opened a text editor on 3MB of HTML.
    const { result } = setup({ kind: "mermaid", content: "graph TD; A-->B;" });

    expect(result.current.fileName).toBe("sales-report-v2.html");

    await act(async () => {
      await result.current.download();
    });

    const blob = (URL.createObjectURL as jest.Mock).mock.calls[0][0] as Blob;
    expect(blob.type).toBe("text/html");
    expect((await readBlob(blob)).toLowerCase()).toContain("<!doctype html>");
    expect(anchors[0].download).toBe("sales-report-v2.html");
  });

  it("names a wrapped svg download for the document it is", async () => {
    const { result } = setup({
      kind: "svg",
      content: '<svg xmlns="http://www.w3.org/2000/svg"></svg>',
    });

    expect(result.current.fileName).toBe("sales-report-v2.html");

    await act(async () => {
      await result.current.download();
    });

    const blob = (URL.createObjectURL as jest.Mock).mock.calls[0][0] as Blob;
    expect(blob.type).toBe("text/html");
    expect((await readBlob(blob)).toLowerCase()).toContain("<!doctype html>");
  });

  it("leaves an unwrapped markdown download as markdown", async () => {
    const { result } = setup({ kind: "markdown", content: "# Title" });

    expect(result.current.fileName).toBe("sales-report-v2.md");

    await act(async () => {
      await result.current.download();
    });

    const blob = (URL.createObjectURL as jest.Mock).mock.calls[0][0] as Blob;
    expect(blob.type).toBe("text/markdown");
    expect(await readBlob(blob)).toBe("# Title");
  });

  it("copies the artifact source and flips to copied", async () => {
    const { result } = setup();

    await act(async () => {
      await result.current.copy();
    });

    expect(writeText).toHaveBeenCalledWith(CHART_DOC);
    expect(result.current.isCopied).toBe(true);
  });

  it("reports a clipboard that refuses instead of failing silently", async () => {
    writeText.mockRejectedValue(new Error("denied"));
    const { result } = setup();

    await act(async () => {
      await result.current.copy();
    });

    expect(setErrorData).toHaveBeenCalledWith({
      title: "Couldn't copy the artifact.",
    });
    expect(consoleError).toHaveBeenCalledWith(
      "Artifact copy failed:",
      expect.objectContaining({ message: "denied" }),
    );
    expect(result.current.isCopied).toBe(false);
  });

  it("inlines the bundled library so the download opens offline", async () => {
    const { result } = setup();

    await act(async () => {
      await result.current.download();
    });

    expect(global.fetch).toHaveBeenCalledWith(
      "http://localhost/artifact-libs/chartjs/4.4.1/chart.umd.js",
    );
    const blob = (URL.createObjectURL as jest.Mock).mock.calls[0][0] as Blob;
    const saved = await readBlob(blob);
    expect(saved).toContain("<script>CHART_LIB_SOURCE</script>");
    expect(saved).not.toContain("artifact-lib:chartjs");
    expect(anchors[0].download).toBe("sales-report-v2.html");
    expect(anchors[0].click).toHaveBeenCalled();
  });

  it("prepares the download with the app's request interceptor in the path", async () => {
    // Regression: the library fetch passed no init object, so the interceptor
    // threw before any request was made and both actions failed.
    const { result } = setup();

    await act(async () => {
      await result.current.download();
    });

    expect(setErrorData).not.toHaveBeenCalled();
    expect(URL.createObjectURL).toHaveBeenCalled();
  });

  it("appends the download anchor to the document and removes it again", async () => {
    const { result } = setup();

    await act(async () => {
      await result.current.download();
    });

    // A detached anchor's click is a no-op in some browsers, so it must be in
    // the document at click time — and gone afterwards.
    expect(clickedWhileConnected).toEqual([true]);
    expect(anchors[0].isConnected).toBe(false);
  });

  it("logs the cause when a download fails and keeps it out of the toast", async () => {
    global.fetch = interceptedFetch({
      ok: false,
      status: 503,
    }) as unknown as typeof fetch;
    const { result } = setup();

    await act(async () => {
      await result.current.download();
    });

    expect(consoleError).toHaveBeenCalledWith(
      "Artifact download failed:",
      expect.objectContaining({
        message: "Artifact library request failed: 503",
      }),
    );
    expect(setErrorData).toHaveBeenCalledWith({
      title: "Couldn't prepare the download.",
    });
  });

  it("logs the cause when a save to Files fails", async () => {
    uploadFile.mockRejectedValueOnce(new Error("507"));
    const { result } = setup();

    await act(async () => {
      await result.current.saveToFiles();
    });

    expect(consoleError).toHaveBeenCalledWith(
      "Artifact save to Files failed:",
      expect.objectContaining({ message: "507" }),
    );
  });

  it("does not fetch anything for a code artifact", async () => {
    const { result } = setup({ kind: "code", content: "print('hi')" });

    await act(async () => {
      await result.current.download();
    });

    expect(global.fetch).not.toHaveBeenCalled();
    const blob = (URL.createObjectURL as jest.Mock).mock.calls[0][0] as Blob;
    await expect(readBlob(blob)).resolves.toBe("print('hi')");
  });

  it("reports a library that cannot be inlined instead of saving a broken file", async () => {
    global.fetch = interceptedFetch({
      ok: false,
      status: 503,
    }) as unknown as typeof fetch;
    const { result } = setup();

    await act(async () => {
      await result.current.download();
    });

    expect(setErrorData).toHaveBeenCalledWith({
      title: "Couldn't prepare the download.",
    });
    expect(URL.createObjectURL).not.toHaveBeenCalled();
  });

  it("uploads the same bytes to Files under the download name", async () => {
    const { result } = setup();

    await act(async () => {
      await result.current.saveToFiles();
    });

    const file = uploadFile.mock.calls[0][0].file as File;
    expect(file.name).toBe("sales-report-v2.html");
    expect(file.type).toBe("text/html");
    await expect(readBlob(file)).resolves.toContain("<script>CHART_LIB_SOURCE");
    expect(setSuccessData).toHaveBeenCalledWith({ title: "Saved to Files" });
  });

  it("reports a failed save", async () => {
    uploadFile.mockRejectedValue(new Error("507"));
    const { result } = setup();

    await act(async () => {
      await result.current.saveToFiles();
    });

    expect(setErrorData).toHaveBeenCalledWith({
      title: "Couldn't save the artifact to Files.",
    });
    expect(result.current.isSaving).toBe(false);
  });
});
