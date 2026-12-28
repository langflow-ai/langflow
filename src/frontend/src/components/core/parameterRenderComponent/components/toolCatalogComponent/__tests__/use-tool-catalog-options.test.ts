import { act, renderHook } from "@testing-library/react";
import useFlowStore from "@/stores/flowStore";
import { useTypesStore } from "@/stores/typesStore";
import type { AllNodeType, EdgeType } from "@/types/flow";
import { useToolCatalogOptions } from "../hooks/use-tool-catalog-options";
import { useWiredTools } from "../hooks/use-wired-tools";
import { action, component, inputField, toolComponent } from "./fixtures";

describe("useToolCatalogOptions", () => {
  beforeEach(() => {
    useTypesStore.setState({ data: {} });
  });

  it("should_report_loading_until_the_palette_arrives", () => {
    const { result } = renderHook(() => useToolCatalogOptions(new Set()));
    expect(result.current.isLoading).toBe(true);
    expect(result.current.groups).toEqual([]);
  });

  it("should_group_tool_capable_components_by_sidebar_category_in_sidebar_order", () => {
    useTypesStore.setState({
      data: {
        // Utilities comes after Data Sources in the sidebar.
        utilities: { CalculatorComponent: toolComponent("Calculator") },
        data_source: {
          URLComponent: toolComponent("URL"),
          APIRequest: toolComponent("API Request"),
          NotATool: component("Plain", { text: inputField() }),
          OldURL: toolComponent("Old URL", { legacy: true }),
        },
        custom_component: { CustomComponent: toolComponent("Custom") },
        models_and_agents: { Agent: toolComponent("Agent") },
        not_in_sidebar: { Hidden: toolComponent("Hidden") },
      },
    });
    const { result } = renderHook(() =>
      useToolCatalogOptions(new Set(["URLComponent"])),
    );

    expect(result.current.isLoading).toBe(false);
    expect(result.current.groups.map((g) => g.category)).toEqual([
      "data_source",
      "utilities",
    ]);
    const dataSource = result.current.groups[0];
    expect(dataSource.label).toBe("Data Sources");
    expect(dataSource.options.map((o) => o.componentType)).toEqual([
      "APIRequest",
      "URLComponent",
    ]);
    expect(
      dataSource.options.find((o) => o.componentType === "URLComponent")
        ?.isWired,
    ).toBe(true);
    expect(dataSource.options[0].isWired).toBe(false);
  });

  it("should_list_a_component_once_when_two_categories_carry_it", () => {
    const shared = toolComponent("URL");
    useTypesStore.setState({
      data: {
        data_source: { URLComponent: shared },
        utilities: { URLComponent: shared },
      },
    });
    const { result } = renderHook(() => useToolCatalogOptions(new Set()));
    const all = result.current.groups.flatMap((g) => g.options);
    expect(all).toHaveLength(1);
  });
});

describe("useWiredTools", () => {
  const node = (id: string, type: string, displayName: string) =>
    ({
      id,
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id,
        type,
        node: {
          ...toolComponent(displayName),
          template: {
            tools_metadata: { value: [action("fetch_content")] },
          },
        },
      },
    }) as unknown as AllNodeType;
  const edge = (source: string, fieldName: string) =>
    ({
      id: `${source}-${fieldName}`,
      source,
      target: "agent",
      data: { targetHandle: { fieldName } },
    }) as unknown as EdgeType;

  it("should_return_only_components_wired_into_the_tools_handle", () => {
    act(() => {
      useFlowStore.setState({
        nodes: [
          node("url-node", "URLComponent", "My URL"),
          node("prompt-node", "Prompt", "Prompt"),
          node("agent", "Agent", "Agent"),
        ],
        edges: [edge("url-node", "tools"), edge("prompt-node", "input_value")],
      });
    });
    const { result } = renderHook(() => useWiredTools("agent"));
    expect(result.current).toEqual([
      {
        kind: "wired",
        id: "url-node",
        label: "My URL",
        componentType: "URLComponent",
        actions: [action("fetch_content")],
      },
    ]);
  });

  it("should_return_nothing_when_no_tool_is_wired", () => {
    act(() => {
      useFlowStore.setState({ nodes: [], edges: [] });
    });
    const { result } = renderHook(() => useWiredTools("agent"));
    expect(result.current).toEqual([]);
  });
});
