import {
  FLOW_IMPORT_MAX_BYTES,
  fetchFlowFromUrl,
  parseFlowImportUrl,
} from "../flow-import-url";

const FLOW_URL = new URL("https://docs.langflow.org/files/flow.json");
const FLOW = { name: "Flow", description: "", data: { nodes: [], edges: [] } };

function respondWith(
  body: string,
  init: { ok?: boolean; contentLength?: string } = {},
) {
  const fetchMock = jest.fn().mockResolvedValue({
    ok: init.ok ?? true,
    headers: {
      get: (name: string) =>
        name === "content-length" ? (init.contentLength ?? null) : null,
    },
    text: async () => body,
  });
  global.fetch = fetchMock as unknown as typeof fetch;
  return fetchMock;
}

describe("parseFlowImportUrl", () => {
  it.each([
    "https://docs.langflow.org/files/flow.json",
    "https://www.langflow.org/templates/flow.json",
    "https://langflow.org/flow.json",
    "  https://docs.langflow.org/files/flow.json  ",
  ])("accepts %s", (raw) => {
    const result = parseFlowImportUrl(raw);

    expect(result.ok).toBe(true);
  });

  it.each([
    [null, "missing"],
    ["", "missing"],
    ["   ", "missing"],
    ["not a url", "malformed"],
    ["/files/flow.json", "malformed"],
    ["https://user:secret@docs.langflow.org/flow.json", "malformed"],
    ["http://docs.langflow.org/files/flow.json", "untrusted"],
    ["https://docs.langflow.org:8443/files/flow.json", "untrusted"],
    ["https://docs.langflow.org.evil.example/flow.json", "untrusted"],
    ["https://evil.example/docs.langflow.org/flow.json", "untrusted"],
    ["https://evil.example/?https://docs.langflow.org/", "untrusted"],
    ["https://sub.docs.langflow.org/flow.json", "untrusted"],
    ["http://localhost:7860/api/v1/flows/", "untrusted"],
    ["javascript:alert(1)", "untrusted"],
    ["data:application/json,{}", "untrusted"],
    ["file:///etc/passwd", "untrusted"],
  ])("rejects %s as %s", (raw, error) => {
    expect(parseFlowImportUrl(raw)).toEqual({ ok: false, error });
  });

  it("rejects a trusted prefix used as credentials for another host", () => {
    const result = parseFlowImportUrl("https://docs.langflow.org@evil.example");

    expect(result.ok).toBe(false);
  });
});

describe("fetchFlowFromUrl", () => {
  it("returns the flow the URL serves", async () => {
    respondWith(JSON.stringify(FLOW));

    await expect(fetchFlowFromUrl(FLOW_URL)).resolves.toEqual({
      ok: true,
      flow: FLOW,
    });
  });

  it("sends no cookies or referrer and refuses redirects", async () => {
    const fetchMock = respondWith(JSON.stringify(FLOW));

    await fetchFlowFromUrl(FLOW_URL);

    expect(fetchMock).toHaveBeenCalledWith(
      FLOW_URL.href,
      expect.objectContaining({
        credentials: "omit",
        redirect: "error",
        referrerPolicy: "no-referrer",
      }),
    );
  });

  it("reports a failed request as unreachable", async () => {
    global.fetch = jest.fn().mockRejectedValue(new TypeError("Failed"));

    await expect(fetchFlowFromUrl(FLOW_URL)).resolves.toEqual({
      ok: false,
      error: "unreachable",
    });
  });

  it("reports a non-2xx response as unreachable", async () => {
    respondWith("Not Found", { ok: false });

    await expect(fetchFlowFromUrl(FLOW_URL)).resolves.toEqual({
      ok: false,
      error: "unreachable",
    });
  });

  it("refuses a file larger than the limit before reading it", async () => {
    respondWith(JSON.stringify(FLOW), {
      contentLength: String(FLOW_IMPORT_MAX_BYTES + 1),
    });

    await expect(fetchFlowFromUrl(FLOW_URL)).resolves.toEqual({
      ok: false,
      error: "tooLarge",
    });
  });

  it("refuses a body larger than the limit when no length is declared", async () => {
    respondWith("x".repeat(FLOW_IMPORT_MAX_BYTES + 1));

    await expect(fetchFlowFromUrl(FLOW_URL)).resolves.toEqual({
      ok: false,
      error: "tooLarge",
    });
  });

  it("rejects only when the caller aborts the request", async () => {
    const controller = new AbortController();
    global.fetch = jest.fn().mockImplementation(() => {
      controller.abort();
      return Promise.reject(new Error("Aborted"));
    });

    await expect(fetchFlowFromUrl(FLOW_URL, controller.signal)).rejects.toThrow(
      "Aborted",
    );
  });

  it.each([
    ["text that isn't JSON", "<html></html>"],
    ["a JSON value that isn't an object", "[]"],
    ["null", "null"],
    ["an object without data", JSON.stringify({ name: "Flow" })],
    ["data without nodes", JSON.stringify({ data: { edges: [] } })],
    ["data without edges", JSON.stringify({ data: { nodes: [] } })],
    ["a component", JSON.stringify({ ...FLOW, is_component: true })],
  ])("reports %s as invalid", async (_label, body) => {
    respondWith(body);

    await expect(fetchFlowFromUrl(FLOW_URL)).resolves.toEqual({
      ok: false,
      error: "invalid",
    });
  });
});
