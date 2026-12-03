import {
  applyFetchRequestHeaders,
  type FetchRequestInit,
  isExternalURL,
} from "../api";

const CUSTOM_HEADERS = { "Accept-Language": "en-US" };

describe("applyFetchRequestHeaders", () => {
  it("does not throw and still adds the headers when called with no init at all", () => {
    // `fetch(url)` is legal; assuming an init object threw a TypeError before
    // any request left the browser.
    const [url, config] = applyFetchRequestHeaders(
      "http://localhost/artifact-libs/chartjs/4.4.1/chart.umd.js",
      undefined,
      CUSTOM_HEADERS,
    );

    expect(url).toBe(
      "http://localhost/artifact-libs/chartjs/4.4.1/chart.umd.js",
    );
    expect(config?.headers).toEqual({
      "Accept-Language": "en-US",
      "x-langflow-client": "playground",
    });
  });

  it("does not throw when the init exists but carries no headers", () => {
    const [, config] = applyFetchRequestHeaders(
      "/api/v1/flows",
      { method: "POST" },
      CUSTOM_HEADERS,
    );

    expect(config?.method).toBe("POST");
    expect(config?.headers).toEqual({
      "Accept-Language": "en-US",
      "x-langflow-client": "playground",
    });
  });

  it("keeps the headers a caller already passed and the object it owns", () => {
    const config: FetchRequestInit = {
      headers: { "Content-Type": "application/json" },
    };

    const [, returned] = applyFetchRequestHeaders(
      "/api/v1/flows",
      config,
      CUSTOM_HEADERS,
    );

    expect(returned).toBe(config);
    expect(config.headers).toEqual({
      "Content-Type": "application/json",
      "Accept-Language": "en-US",
      "x-langflow-client": "playground",
    });
  });

  it("does not add headers to an external URL, with or without an init", () => {
    const config: FetchRequestInit = { headers: {} };

    expect(
      applyFetchRequestHeaders(
        "https://api.segment.io/v1/track",
        config,
        CUSTOM_HEADERS,
      )[1],
    ).toBe(config);
    expect(config.headers).toEqual({});
    expect(
      applyFetchRequestHeaders(
        "https://raw.githubusercontent.com/x",
        undefined,
        CUSTOM_HEADERS,
      )[1],
    ).toBeUndefined();
  });

  it("adds only the client header when there are no custom headers", () => {
    const [, config] = applyFetchRequestHeaders("/api/v1/flows", undefined, {});

    expect(config?.headers).toEqual({ "x-langflow-client": "playground" });
  });
});

describe("isExternalURL", () => {
  it("treats same-origin paths and unknown hosts as internal", () => {
    expect(isExternalURL("/artifact-libs/chartjs/4.4.1/chart.umd.js")).toBe(
      false,
    );
    expect(isExternalURL("http://localhost/api/v1/flows")).toBe(false);
    expect(isExternalURL("https://example.com/x")).toBe(false);
  });

  it("treats the known external domains as external", () => {
    expect(isExternalURL("https://api.github.com/repos/langflow-ai")).toBe(
      true,
    );
    expect(isExternalURL("https://cdn.sprig.com/shim.js")).toBe(true);
  });
});
