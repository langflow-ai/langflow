import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { FlowType } from "@/types/flow";
import {
  expectSecretsScrubbed,
  LITERAL_KEY,
  makeSecretFlow,
} from "@/utils/__tests__/fixtures/secret-flow";
import ListComponent from "../index";

const mockCustomDownloadFlow = jest.fn();
const mockExportModal = jest.fn();
jest.mock("@/customization/utils/custom-reactFlowUtils", () => ({
  customDownloadFlow: (...args: unknown[]) => mockCustomDownloadFlow(...args),
}));
jest.mock("react-router-dom", () => ({
  useParams: () => ({ folderId: undefined }),
}));
jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => jest.fn(),
}));
jest.mock("@/hooks/flows/use-delete-flow", () => ({
  __esModule: true,
  default: () => ({ deleteFlow: jest.fn() }),
}));
jest.mock("@/modals/deleteConfirmationModal", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/modals/exportModal", () => ({
  __esModule: true,
  default: (props: { open: boolean }) => {
    mockExportModal(props.open);
    return null;
  },
}));
jest.mock("@/modals/flowSettingsModal", () => ({
  __esModule: true,
  default: () => null,
}));
// Stand-in for the menu items so the test can reach the export action.
jest.mock("@/pages/MainPage/components/dropdown", () => ({
  __esModule: true,
  default: ({ handleExport }: { handleExport: () => void }) => (
    <button type="button" onClick={handleExport}>
      export-card
    </button>
  ),
}));

const exportCard = async (flow: FlowType) => {
  render(
    <ListComponent flowData={flow} selected={false} setSelected={jest.fn()} />,
  );
  await act(async () => {});
  const user = userEvent.setup();
  await user.click(screen.getByTestId("home-dropdown-menu"));
  await user.click(await screen.findByText("export-card"));
};

describe("Flow list card export", () => {
  beforeEach(() => jest.clearAllMocks());

  it("should_clear_literal_keys_and_keep_global_variables_when_a_component_is_exported", async () => {
    await exportCard(makeSecretFlow({ is_component: true }));

    expect(mockCustomDownloadFlow).toHaveBeenCalledTimes(1);
    const [, json] = mockCustomDownloadFlow.mock.calls[0];
    expect(json).not.toContain(LITERAL_KEY);
    expectSecretsScrubbed(JSON.parse(json));
  });

  it("should_open_the_export_modal_instead_of_downloading_when_a_flow_is_exported", async () => {
    await exportCard(makeSecretFlow());

    expect(mockCustomDownloadFlow).not.toHaveBeenCalled();
    expect(mockExportModal).toHaveBeenLastCalledWith(true);
  });
});
