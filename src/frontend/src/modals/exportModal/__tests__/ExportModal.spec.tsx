import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { ReactNode } from "react";
import { TooltipProvider } from "@/components/ui/tooltip";
import type { FlowType } from "@/types/flow";

const downloadFlowMock = jest.fn();
const removeApiKeysMock = jest.fn(
  (flow: FlowType, _templates?: unknown) => flow,
);
let currentFlowMock: FlowType | undefined;

// IMPORTANT: ExportModal imports reactflowUtils via a relative path.
// Mock the same underlying module file so the component uses our mock.
jest.mock("../../../utils/reactflowUtils", () => ({
  downloadFlow: (...args: unknown[]) => downloadFlowMock(...args),
  removeApiKeys: (flow: FlowType, templates?: unknown) =>
    removeApiKeysMock(flow, templates),
}));

jest.mock("@/customization/utils/analytics", () => ({
  track: jest.fn(),
}));

jest.mock("@/stores/flowStore", () => {
  return {
    __esModule: true,
    default: (
      selector: (state: {
        currentFlow: FlowType | undefined;
        isBuilding: boolean;
      }) => unknown,
    ) =>
      selector({
        currentFlow: currentFlowMock,
        isBuilding: false,
      }),
  };
});

jest.mock("@/stores/alertStore", () => {
  return {
    __esModule: true,
    default: (
      selector: (state: {
        setSuccessData: jest.Mock;
        setNoticeData: jest.Mock;
      }) => unknown,
    ) =>
      selector({
        setSuccessData: jest.fn(),
        setNoticeData: jest.fn(),
      }),
  };
});

const templatesMock = { AstraDB: { template: {} } };
jest.mock("@/stores/typesStore", () => ({
  useTypesStore: (selector: (state: { templates: unknown }) => unknown) =>
    selector({ templates: templatesMock }),
}));

jest.mock("@/stores/darkStore", () => ({
  useDarkStore: (selector: (state: { version: string }) => unknown) =>
    selector({ version: "0.0.0-test" }),
}));

// Mock BaseModal so clicking the submit button reliably triggers onSubmit in Jest.
jest.mock("../../baseModal", () => {
  const React = require("react");

  type ChildrenProps = { children?: ReactNode };

  function BaseModal({
    children,
    open,
    onSubmit,
  }: ChildrenProps & { open?: boolean; onSubmit?: () => void }) {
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

  BaseModal.Trigger = ({ children }: ChildrenProps) =>
    React.createElement(React.Fragment, null, children);
  BaseModal.Header = ({ children }: ChildrenProps) =>
    React.createElement("div", null, children);
  BaseModal.Content = ({ children }: ChildrenProps) =>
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

  it("should pass the component templates when exporting without API keys", async () => {
    const user = userEvent.setup();
    const flowData = {
      id: "flow-3",
      name: "Flow 3",
      description: "desc3",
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
      expect(removeApiKeysMock).toHaveBeenCalledWith(
        expect.objectContaining({ id: "flow-3" }),
        templatesMock,
      ),
    );
  });
});
