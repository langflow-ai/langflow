import { act, renderHook } from "@testing-library/react";

const apiGetMock = jest.fn();
const apiPostMock = jest.fn();
const navigateMock = jest.fn();
const setSuccessDataMock = jest.fn();
let evalsFlag: boolean | undefined = true;

jest.mock("@/controllers/API/api", () => ({
  api: {
    get: (...args: unknown[]) => apiGetMock(...args),
    post: (...args: unknown[]) => apiPostMock(...args),
  },
}));

jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: (key: string) => `http://localhost/api/v1/${key.toLowerCase()}`,
}));

jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => navigateMock,
}));

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (
    selector: (state: { setSuccessData: typeof setSuccessDataMock }) => unknown,
  ) => selector({ setSuccessData: setSuccessDataMock }),
}));

jest.mock("@/stores/utilityStore", () => ({
  useUtilityStore: {
    getState: () => ({ featureFlags: { evals: evalsFlag } }),
  },
}));

jest.mock("@/i18n", () => ({
  __esModule: true,
  default: { t: (key: string) => key },
}));

import { useAgentNavigation } from "../use-agent-navigation";

const BASE = "http://localhost/api/v1/flows/events/navigation";
const FLOW_ID = "1c2d3e4f-5a6b-4c7d-8e9f-0a1b2c3d4e5f";

const pending = (
  ...requests: { id: string; page: string; flow_id?: string | null }[]
) => ({
  data: {
    requests: requests.map((r) => ({ flow_id: null, ...r })),
  },
});

const setVisibility = (value: "visible" | "hidden") =>
  Object.defineProperty(document, "visibilityState", {
    configurable: true,
    value,
  });

async function mount() {
  const hook = renderHook(() => useAgentNavigation());
  await act(async () => {});
  return hook;
}

async function nextPoll() {
  await act(async () => {
    jest.advanceTimersByTime(3000);
  });
}

describe("useAgentNavigation", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    jest.useFakeTimers();
    evalsFlag = true;
    setVisibility("visible");
    apiGetMock.mockResolvedValue(pending());
    apiPostMock.mockResolvedValue({ data: {} });
  });

  afterEach(() => {
    jest.useRealTimers();
  });

  it("claims a request and opens the page it names", async () => {
    apiGetMock.mockResolvedValueOnce(
      pending({ id: "r1", page: "model_providers" }),
    );

    await mount();

    expect(apiGetMock).toHaveBeenCalledWith(BASE);
    expect(apiPostMock).toHaveBeenCalledWith(`${BASE}/r1/claim`, {
      outcome: "opened",
    });
    expect(navigateMock).toHaveBeenCalledWith("/settings/model-providers");
    expect(setSuccessDataMock).toHaveBeenCalledWith({
      title: "agentActivity.openedPage",
    });
  });

  it("opens a flow on the canvas", async () => {
    apiGetMock.mockResolvedValueOnce(
      pending({ id: "r1", page: "flow", flow_id: FLOW_ID }),
    );

    await mount();

    expect(navigateMock).toHaveBeenCalledWith(`/flow/${FLOW_ID}`);
  });

  it("stays put when another tab claimed the request first", async () => {
    apiGetMock.mockResolvedValueOnce(pending({ id: "r1", page: "settings" }));
    apiPostMock.mockRejectedValueOnce({ response: { status: 409 } });

    await mount();

    expect(navigateMock).not.toHaveBeenCalled();
    expect(setSuccessDataMock).not.toHaveBeenCalled();
  });

  it("reports a page this Langflow does not serve and stays put", async () => {
    evalsFlag = false;
    apiGetMock.mockResolvedValueOnce(
      pending({ id: "r1", page: "evaluations" }),
    );

    await mount();

    expect(apiPostMock).toHaveBeenCalledWith(`${BASE}/r1/claim`, {
      outcome: "unavailable",
    });
    expect(navigateMock).not.toHaveBeenCalled();
  });

  it.each([
    ["an unknown page", { id: "r1", page: "https://evil.example" }],
    [
      "a flow id that is not a UUID",
      { id: "r1", page: "flow", flow_id: "../settings" },
    ],
  ])("never builds an address from %s", async (_label, request) => {
    apiGetMock.mockResolvedValueOnce(pending(request));

    await mount();

    expect(apiPostMock).toHaveBeenCalledWith(`${BASE}/r1/claim`, {
      outcome: "unavailable",
    });
    expect(navigateMock).not.toHaveBeenCalled();
  });

  it("leaves requests to a tab in view", async () => {
    setVisibility("hidden");
    await mount();
    await nextPoll();

    expect(apiGetMock).not.toHaveBeenCalled();
  });

  it("keeps polling after a failed poll and opens the next request", async () => {
    const warn = jest.spyOn(console, "warn").mockImplementation(() => {});
    apiGetMock
      .mockRejectedValueOnce(new Error("offline"))
      .mockResolvedValueOnce(pending({ id: "r2", page: "api_keys" }));

    await mount();
    await nextPoll();

    expect(navigateMock).toHaveBeenCalledWith("/settings/api-keys");
    warn.mockRestore();
  });

  it("opens requests in the order the agent made them", async () => {
    apiGetMock.mockResolvedValueOnce(
      pending({ id: "r1", page: "settings" }, { id: "r2", page: "messages" }),
    );

    await mount();

    expect(navigateMock.mock.calls).toEqual([
      ["/settings/general"],
      ["/settings/messages"],
    ]);
  });

  it("stops polling when the page unmounts", async () => {
    const hook = await mount();
    hook.unmount();
    apiGetMock.mockClear();
    await nextPoll();

    expect(apiGetMock).not.toHaveBeenCalled();
  });
});
