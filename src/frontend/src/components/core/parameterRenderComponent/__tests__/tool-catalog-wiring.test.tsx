import { render, screen } from "@testing-library/react";
import { computeDisplayHandle } from "@/CustomNodes/GenericNode/components/RenderInputParameters/utils";
import { ParameterRenderComponent } from "..";

const mockCatalog = jest.fn((_props: Record<string, unknown>) => (
  <div data-testid="tool-catalog" />
));
jest.mock("../components/toolCatalogComponent/tool-catalog-component", () => ({
  __esModule: true,
  default: (props: Record<string, unknown>) => mockCatalog(props),
}));

// ParameterRenderComponent's module-level imports pull in every widget it can
// dispatch to, so each needs a trivial stub for the module to load (see
// aria-labelledby.test.tsx). Only the tool_catalog seam is inspected here.
jest.mock(
  "@/components/core/parameterRenderComponent/components/codeAreaComponent",
  () => () => <div data-testid="widget" />,
);
jest.mock(
  "@/components/core/parameterRenderComponent/components/dataDisplayComponent",
  () => () => <div data-testid="widget" />,
);
jest.mock(
  "@/components/core/parameterRenderComponent/components/dbProviderInputComponent",
  () => () => <div data-testid="widget" />,
);
jest.mock(
  "@/components/core/parameterRenderComponent/components/modelInputComponent",
  () => () => <div data-testid="widget" />,
);
jest.mock(
  "@/components/core/parameterRenderComponent/components/sliderComponent",
  () => () => <div data-testid="widget" />,
);
jest.mock(
  "@/components/core/parameterRenderComponent/components/TableNodeComponent",
  () => () => <div data-testid="widget" />,
);
jest.mock(
  "@/components/core/parameterRenderComponent/components/tabComponent",
  () => () => <div data-testid="widget" />,
);
jest.mock("@/customization/components/custom-connectionComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("@/customization/components/custom-input-file", () => () => (
  <div data-testid="widget" />
));
jest.mock("@/customization/components/custom-linkComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/accordionPromptComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/actionPickerComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/dictComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/durationComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/emptyParameterComponent", () => ({
  EmptyParameterComponent: () => <div data-testid="widget" />,
}));
jest.mock("../components/floatComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/inputListComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/intComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/keypairListComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/mcpComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/multiselectComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/mustachePromptComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/promptComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/queryComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/sortableListComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/strRenderComponent", () => ({
  StrRenderComponent: () => <div data-testid="widget" />,
}));
jest.mock("../components/ToolsComponent", () => () => (
  <div data-testid="widget" />
));
jest.mock("../components/toggleShadComponent", () => () => (
  <div data-testid="widget" />
));

const nodeClass = { display_name: "Agent", template: {} } as never;

describe("tool_catalog field wiring", () => {
  it("should_render_the_tool_catalog_for_a_tool_catalog_field", () => {
    render(
      <ParameterRenderComponent
        handleOnNewValue={jest.fn()}
        name="tool_catalog"
        nodeId="agent-1"
        templateData={{ type: "tool_catalog", name: "tool_catalog" }}
        templateValue={[{ id: "r" }]}
        editNode={false}
        showParameter
        inspectionPanel={false}
        handleNodeClass={jest.fn()}
        nodeClass={nodeClass}
        disabled={false}
      />,
    );

    expect(screen.getByTestId("tool-catalog")).toBeInTheDocument();
    expect(mockCatalog).toHaveBeenCalledWith(
      expect.objectContaining({
        nodeId: "agent-1",
        nodeClass,
        value: [{ id: "r" }],
        id: "tool_catalog_tool_catalog_tool_catalog",
      }),
    );
  });

  it("should_not_give_the_tool_catalog_field_a_connection_handle", () => {
    expect(computeDisplayHandle({ type: "tool_catalog" }, false)).toBe(false);
    expect(computeDisplayHandle({ type: "not_a_widget" }, false)).toBe(true);
  });
});
