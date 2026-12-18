import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { FlowType } from "@/types/flow";
import {
  expectSecretsScrubbed,
  LITERAL_KEY,
  makeSecretFlow,
} from "@/utils/__tests__/fixtures/secret-flow";
import ShareModal from "../index";

const mockCustomDownloadNodeJson = jest.fn();
jest.mock("@/customization/utils/custom-download-json", () => ({
  customDownloadNodeJson: (flow: FlowType) => mockCustomDownloadNodeJson(flow),
}));
jest.mock("@/controllers/API", () => ({
  getStoreComponents: jest.fn().mockResolvedValue({ results: [] }),
  saveFlowStore: jest.fn().mockResolvedValue({}),
  updateFlowStore: jest.fn().mockResolvedValue({}),
}));
jest.mock("@/hooks/flows/use-save-flow", () => ({
  __esModule: true,
  default: () => jest.fn(),
}));
const mockAlertState = { setSuccessData: jest.fn(), setErrorData: jest.fn() };
jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector: (state: unknown) => unknown) => selector(mockAlertState),
}));
const mockStoreState = { hasStore: false, hasApiKey: false };
jest.mock("@/stores/storeStore", () => ({
  useStoreStore: (selector: (state: unknown) => unknown) =>
    selector(mockStoreState),
}));
const mockUtilityState = { tags: [] as unknown[] };
jest.mock("@/stores/utilityStore", () => ({
  useUtilityStore: (selector: (state: unknown) => unknown) =>
    selector(mockUtilityState),
}));

const exportComponent = async (component: FlowType) => {
  render(
    <ShareModal open setOpen={jest.fn()} is_component component={component} />,
  );
  await userEvent.click(screen.getByRole("button", { name: /export/i }));
  expect(mockCustomDownloadNodeJson).toHaveBeenCalledTimes(1);
  return mockCustomDownloadNodeJson.mock.calls[0][0];
};

describe("ShareModal component export", () => {
  beforeEach(() => jest.clearAllMocks());

  it("should_clear_literal_keys_and_keep_global_variables", async () => {
    const exported = await exportComponent(
      makeSecretFlow({ is_component: true }),
    );

    expect(JSON.stringify(exported)).not.toContain(LITERAL_KEY);
    expectSecretsScrubbed(exported);
  });

  it("should_export_a_component_with_no_data", async () => {
    const exported = await exportComponent({
      id: "component-1",
      name: "Summarizer",
      description: "",
      data: null,
      is_component: true,
    } as unknown as FlowType);

    expect(exported).toEqual(expect.objectContaining({ data: null }));
  });
});
