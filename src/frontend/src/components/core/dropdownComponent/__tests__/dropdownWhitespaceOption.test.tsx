import { fireEvent, render, screen } from "@testing-library/react";
import { type ReactNode, useState } from "react";
import { useGetModelProviders } from "@/controllers/API/queries/models/use-get-model-providers";
import type { APIClassType } from "@/types/api";
import Dropdown from "../index";

// Unlike the other dropdown tests, this file keeps the real cmdk-based
// `@/components/ui/command`: cmdk trims item values before calling `onSelect`,
// and that is the behavior under test.

interface MockChildrenProps {
  children: ReactNode;
}

interface MockButtonProps extends Record<string, unknown> {
  children: ReactNode;
}

type MockStoreSelectorFn<T> = (state: T) => unknown;

jest.mock("@radix-ui/react-popover", () => ({
  PopoverAnchor: ({ children }: MockChildrenProps) => <div>{children}</div>,
}));

jest.mock("@/CustomNodes/GenericNode/components/NodeDialogComponent", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("@/CustomNodes/helpers/mutate-template", () => ({
  mutateTemplate: jest.fn(),
}));

jest.mock("@/components/common/loadingTextComponent", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("@/constants/constants", () => ({
  RECEIVING_INPUT_VALUE: "Receiving input",
  SELECT_AN_OPTION: "Select an option",
}));

jest.mock("@/controllers/API/queries/nodes/use-post-template-value", () => ({
  usePostTemplateValue: () => ({ mutateAsync: jest.fn() }),
}));

jest.mock("@/controllers/API/queries/models/use-get-model-providers", () => ({
  useGetModelProviders: jest.fn(),
}));

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: (selector?: MockStoreSelectorFn<{ setErrorData: jest.Mock }>) =>
    selector ? selector({ setErrorData: jest.fn() }) : {},
}));

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector?: MockStoreSelectorFn<{ nodes: unknown[] }>) =>
    selector ? selector({ nodes: [] }) : {},
}));

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector?: MockStoreSelectorFn<{ currentFlowId: string }>) =>
    selector ? selector({ currentFlowId: "flow-one" }) : {},
}));

jest.mock("@/stores/typesStore", () => ({
  useTypesStore: (
    selector?: MockStoreSelectorFn<{ types: Record<string, unknown> }>,
  ) => (selector ? selector({ types: {} }) : {}),
}));

jest.mock("@/utils/reactflowUtils", () => ({
  scapedJSONStringfy: jest.fn((v: unknown) => JSON.stringify(v)),
}));

jest.mock("@/utils/stringManipulation", () => ({
  convertStringToHTML: jest.fn((v: string) => v),
  getStatusColor: jest.fn(() => ""),
}));

jest.mock("@/utils/utils", () => ({
  cn: (...args: (string | boolean | undefined)[]) =>
    args.filter(Boolean).join(" "),
  filterNullOptions: (opts: (string | null)[]) =>
    opts?.filter((o): o is string => o != null) ?? [],
  formatName: (name: string) => ({ firstWord: name }),
  groupByFamily: jest.fn(() => ({})),
}));

jest.mock("@/components/common/shadTooltipComponent", () => ({
  __esModule: true,
  default: ({ children }: MockChildrenProps) => <div>{children}</div>,
}));

jest.mock("@/components/ui/button", () => ({
  Button: ({ children, ...props }: MockButtonProps) => (
    <button {...props}>{children}</button>
  ),
}));

jest.mock("@/components/ui/popover", () => ({
  Popover: ({ children }: MockChildrenProps) => <div>{children}</div>,
  PopoverContent: ({ children }: MockChildrenProps) => <div>{children}</div>,
  PopoverContentWithoutPortal: ({ children }: MockChildrenProps) => (
    <div>{children}</div>
  ),
  PopoverTrigger: ({ children }: MockChildrenProps) => <div>{children}</div>,
}));

const mockNodeClass: APIClassType = {
  template: {},
  display_name: "Test",
  documentation: "",
  description: "",
};

const mockUseGetModelProviders = useGetModelProviders as jest.Mock;

beforeAll(() => {
  // cmdk scrolls the highlighted item into view, and jsdom does not implement
  // scrollIntoView.
  Element.prototype.scrollIntoView = jest.fn();
});

beforeEach(() => {
  jest.clearAllMocks();
  mockUseGetModelProviders.mockReturnValue({
    data: undefined,
    isLoading: false,
    isFetching: false,
    isError: false,
  });
});

// Holds the selected value like a node template does, so the dropdown's
// "value is not among the options" reset effect runs after a selection.
function StatefulDropdown({
  options,
  onSelectSpy,
}: {
  options: string[];
  onSelectSpy: jest.Mock;
}) {
  const [value, setValue] = useState("");

  return (
    <Dropdown
      value={value}
      options={options}
      optionsMetaData={options.map((_, index) => ({ id: `flow-${index}` }))}
      onSelect={(newValue, dbValue, snapshot, selectedMetadata) => {
        onSelectSpy(newValue, dbValue, snapshot, selectedMetadata);
        setValue(newValue);
      }}
      name="flow_name_selected"
      nodeId="test-node"
      nodeClass={mockNodeClass}
      handleNodeClass={jest.fn()}
      id="test-dropdown"
      editNode={false}
      handleOnNewValue={jest.fn()}
      disabled={false}
    />
  );
}

describe("Dropdown options with leading or trailing whitespace", () => {
  /**
   * GIVEN: Options whose text starts or ends with a space, such as Run Flow's
   *        list of user-defined flow names
   * WHEN:  The user selects one of them
   * THEN:  The exact option string is selected, with its metadata, and the
   *        value is not reset to empty
   */
  it.each([
    ["leading", " Child flow"],
    ["trailing", "Child flow "],
  ])("should_keep_option_with_%s_whitespace_selected", (_, option) => {
    const onSelectSpy = jest.fn();

    render(
      <StatefulDropdown
        options={[option, "Other flow"]}
        onSelectSpy={onSelectSpy}
      />,
    );

    // Testing Library trims the `${option}-0-option` test id before matching,
    // so target the option's inner container instead.
    fireEvent.click(screen.getByTestId("dropdown-option-0-container"));

    expect(onSelectSpy).toHaveBeenCalledWith(option, undefined, undefined, {
      id: "flow-0",
    });
    expect(onSelectSpy).not.toHaveBeenCalledWith("", undefined, true);
  });
});
