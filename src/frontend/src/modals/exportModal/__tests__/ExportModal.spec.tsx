import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { FlowType } from "@/types/flow";
import {
  expectSecretsScrubbed,
  LITERAL_KEY,
  makeSecretFlow,
} from "@/utils/__tests__/fixtures/secret-flow";

const downloadFlowMock = jest.fn();
const removeApiKeysMock = jest.fn((flow: FlowType) =>
  jest.requireActual("../../../utils/reactflowUtils").removeApiKeys(flow),
);
let currentFlowMock: FlowType | undefined;

// IMPORTANT: ExportModal imports reactflowUtils via a relative path.
// Mock the same underlying module file so the component uses our mock.
jest.mock("../../../utils/reactflowUtils", () => ({
  downloadFlow: (...args: unknown[]) => downloadFlowMock(...args),
  removeApiKeys: (flow: FlowType) => removeApiKeysMock(flow),
}));

jest.mock("@/customization/utils/analytics", () => ({
  track: jest.fn(),
}));

jest.mock("@/stores/flowStore", () => {
  return {
    __esModule: true,
    default: (selector: (state: unknown) => unknown) =>
      selector({
        currentFlow: currentFlowMock,
        isBuilding: false,
      }),
  };
});

jest.mock("@/stores/alertStore", () => {
  return {
    __esModule: true,
    default: (selector: (state: unknown) => unknown) =>
      selector({
        setSuccessData: jest.fn(),
        setNoticeData: jest.fn(),
      }),
  };
});

jest.mock("@/stores/darkStore", () => ({
  useDarkStore: (selector: (state: unknown) => unknown) =>
    selector({ version: "0.0.0-test" }),
}));

// Mock BaseModal so clicking the submit button reliably triggers onSubmit in Jest.
jest.mock("../../baseModal", () => {
  const React = require("react");

  function BaseModal({
    children,
    open,
    onSubmit,
  }: {
    children?: ReactNode;
    open: boolean;
    onSubmit?: () => void;
  }) {
    if (!open) return null;
    return React.createElement(
      "div",
      null,
      children,
      React.createElement(
        "button",
        {
          type: "button",
          "data-testid": "modal-export-button",
          onClick: () => onSubmit?.(),
        },
        "Export",
      ),
    );
  }

  BaseModal.Trigger = ({ children }: { children?: ReactNode }) =>
    React.createElement(React.Fragment, null, children);
  BaseModal.Header = ({ children }: { children?: ReactNode }) =>
    React.createElement("div", null, children);
  BaseModal.Content = ({ children }: { children?: ReactNode }) =>
    React.createElement("div", null, children);
  BaseModal.Footer = () => null;

  return {
    __esModule: true,
    default: BaseModal,
  };
});

import ExportModal from "../index";

describe("ExportModal", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("includes locked property when exporting", async () => {
    const user = userEvent.setup();

    const flowData = {
      id: "flow-1",
      name: "My Flow",
      description: "desc",
      locked: true,
      data: { nodes: [], edges: [] },
    } as unknown as FlowType;
    currentFlowMock = flowData;

    render(
      <TooltipProvider>
        <ExportModal open={true} setOpen={jest.fn()} flowData={flowData}>
          <button type="button">Open</button>
        </ExportModal>
      </TooltipProvider>,
    );

    await user.click(screen.getByTestId("modal-export-button"));

    await waitFor(() =>
      expect(downloadFlowMock).toHaveBeenCalledWith(
        expect.objectContaining({
          id: "flow-1",
          locked: true,
        }),
        "My Flow",
        "desc",
      ),
    );
  });

  it("uses the switch value when toggled before exporting", async () => {
    const user = userEvent.setup();

    const flowData = {
      id: "flow-2",
      name: "Flow 2",
      description: "desc2",
      locked: false,
      data: { nodes: [], edges: [] },
    } as unknown as FlowType;
    currentFlowMock = flowData;

    render(
      <TooltipProvider>
        <ExportModal open={true} setOpen={jest.fn()} flowData={flowData}>
          <button type="button">Open</button>
        </ExportModal>
      </TooltipProvider>,
    );

    // Toggle the "Lock Flow" switch
    await user.click(screen.getByTestId("lock-flow-switch"));
    await waitFor(() =>
      expect(screen.getByTestId("lock-flow-switch")).toHaveAttribute(
        "data-state",
        "checked",
      ),
    );
    await user.click(screen.getByTestId("modal-export-button"));

    await waitFor(() =>
      expect(downloadFlowMock).toHaveBeenCalledWith(
        expect.objectContaining({
          id: "flow-2",
          locked: true,
        }),
        "Flow 2",
        "desc2",
      ),
    );
  });

  const exportSecretFlow = async (saveWithKeys: boolean) => {
    const user = userEvent.setup();
    const flowData = makeSecretFlow();
    currentFlowMock = flowData;
    render(
      <TooltipProvider>
        <ExportModal open={true} setOpen={jest.fn()} flowData={flowData}>
          <button type="button">Open</button>
        </ExportModal>
      </TooltipProvider>,
    );
    if (saveWithKeys) {
      await user.click(screen.getByRole("checkbox"));
    }
    await user.click(screen.getByTestId("modal-export-button"));
    await waitFor(() => expect(downloadFlowMock).toHaveBeenCalled());
    return downloadFlowMock.mock.calls[0][0];
  };

  it("should_clear_literal_keys_and_keep_global_variables_by_default", async () => {
    const exported = await exportSecretFlow(false);

    expect(JSON.stringify(exported)).not.toContain(LITERAL_KEY);
    expectSecretsScrubbed(exported);
  });

  it("should_keep_literal_keys_when_save_with_api_keys_is_checked", async () => {
    const exported = await exportSecretFlow(true);

    expect(removeApiKeysMock).not.toHaveBeenCalled();
    expect(JSON.stringify(exported)).toContain(LITERAL_KEY);
  });
});
