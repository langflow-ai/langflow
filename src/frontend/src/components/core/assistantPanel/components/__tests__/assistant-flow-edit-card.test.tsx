import { act, fireEvent, render, screen } from "@testing-library/react";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import type { AllNodeType } from "@/types/flow";
import { FlowEditCarousel } from "../assistant-flow-edit-card";

const LONG =
  "Set system_prompt to 'You are an animal onomatopoeia assistant. Your job is to help the user identify the sound an animal makes by using the AnimalSoundComponent tool whenever an animal name is provided or inferred from the request. Always use the tool before answering.'";
const SHORT = "Set temperature to 0.7";

function makeAction(description: string) {
  return {
    id: "a1",
    type: "edit_field" as const,
    description,
    component_id: "Agent-1",
    component_type: "Agent",
    field: "system_prompt",
    old_value: "old",
    new_value: "new",
    patch: [],
    status: "pending" as const,
  };
}

function renderCard(description: string) {
  render(
    <FlowEditCarousel
      actions={[makeAction(description)]}
      onUpdateAction={jest.fn()}
    />,
  );
}

// The summary is now a short, clean one-line preview (backend collapses
// whitespace + truncates), so it no longer trips the description-length
// clamp. The user must STILL be able to review the FULL proposed value
// before approving — Show more must key off the value, not the summary,
// and expand to the complete value with real line breaks.
const CLEAN_SUMMARY =
  'Set system_prompt to "You are an animal onomatopoeia assistant. Use the tool…" on Agent';
const FULL_VALUE =
  "You are an animal onomatopoeia assistant.\nUse the tool.\n- rule one\n- rule two\nUNIQUE_TAIL_MARKER_42";

function renderValueCard() {
  const action = {
    id: "a1",
    type: "edit_field" as const,
    description: CLEAN_SUMMARY,
    component_id: "Agent-1",
    component_type: "Agent",
    field: "system_prompt",
    old_value: "You are an old assistant.",
    new_value: FULL_VALUE,
    patch: [],
    status: "pending" as const,
  };
  render(<FlowEditCarousel actions={[action]} onUpdateAction={jest.fn()} />);
}

describe("FlowEditCard — full value review (regression)", () => {
  it("should_offer_show_more_when_value_is_long_even_if_summary_is_short", () => {
    renderValueCard();
    expect(screen.getByText(CLEAN_SUMMARY)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /show more/i }),
    ).toBeInTheDocument();
  });

  it("should_reveal_the_full_value_only_after_show_more", () => {
    renderValueCard();
    expect(screen.queryByText(/UNIQUE_TAIL_MARKER_42/)).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /show more/i }));

    expect(screen.getByText(/UNIQUE_TAIL_MARKER_42/)).toBeInTheDocument();
    expect(screen.getByText(/rule one/)).toBeInTheDocument();
  });

  it("should_use_the_same_ghost_emerald_button_pattern_as_other_cards", () => {
    renderValueCard();
    const accept = screen.getByRole("button", { name: /accept/i });
    const dismiss = screen.getByRole("button", { name: /dismiss/i });
    // Affirmative action matches the emerald ghost pattern used by the
    // plan / flow / component cards — NOT the old solid bg-primary.
    expect(accept.className).toContain("text-accent-emerald-foreground");
    expect(accept.className).not.toContain("bg-primary");
    expect(dismiss.className).not.toContain("bg-secondary-foreground");
  });
});

describe("FlowEditCarousel — what Accept changes on the canvas", () => {
  const agent = (id: string, frozen = false) =>
    ({
      id,
      type: "genericNode",
      position: { x: 0, y: 0 },
      data: {
        id,
        type: "Agent",
        node: {
          display_name: id,
          frozen,
          template: { system_prompt: { type: "str", value: "Old" } },
        },
      },
    }) as unknown as AllNodeType;
  const nodeOf = (id: string) => {
    const node = useFlowStore.getState().getNode(id);
    return node?.type === "genericNode" ? node.data.node : undefined;
  };
  const prompts = () =>
    Object.fromEntries(
      useFlowStore
        .getState()
        .nodes.map(({ id }) => [id, nodeOf(id)?.template.system_prompt.value]),
    );
  const onUpdateAction = jest.fn();
  const show = (...ids: string[]) =>
    render(
      <FlowEditCarousel
        actions={ids.map((id) => ({
          ...makeAction(`Set system_prompt on ${id}`),
          id: `edit-${id}`,
          component_id: id,
          new_value: `New for ${id}`,
        }))}
        onUpdateAction={onUpdateAction}
      />,
    );

  beforeEach(() => {
    onUpdateAction.mockClear();
    useAlertStore.setState({ errorData: { title: "", list: [] } });
    useFlowStore.setState({
      nodes: ["Agent-1", "Agent-2", "Agent-3"].map((id) => agent(id)),
      edges: [],
    });
  });

  it("applies every pending edit at once", () => {
    show("Agent-1", "Agent-2");
    fireEvent.click(screen.getByRole("button", { name: /accept all/i }));

    expect(prompts()).toEqual({
      "Agent-1": "New for Agent-1",
      "Agent-2": "New for Agent-2",
      "Agent-3": "Old",
    });
    expect(onUpdateAction.mock.calls).toEqual([
      ["edit-Agent-1", "applied"],
      ["edit-Agent-2", "applied"],
    ]);
  });

  it("changes the component that the edit names after another one was deleted", () => {
    show("Agent-2");
    act(() => useFlowStore.getState().deleteNode("Agent-1"));
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));

    expect(prompts()).toEqual({
      "Agent-2": "New for Agent-2",
      "Agent-3": "Old",
    });
  });

  it.each(["Accept", "Accept All"])(
    "uses a legacy copy's component ID for %s even when the canvas ID changed",
    (button) => {
      const copy = { ...agent("Agent-1"), id: "Agent-copy" };
      useFlowStore.setState({ nodes: [copy, agent("Agent-2")] });
      show("Agent-1", "Agent-2");
      fireEvent.click(
        screen.getByRole("button", {
          name: button === "Accept" ? "Accept" : /accept all/i,
        }),
      );
      expect(prompts()).toEqual({
        "Agent-copy": "New for Agent-1",
        "Agent-2": button === "Accept" ? "Old" : "New for Agent-2",
      });
      expect(onUpdateAction).toHaveBeenCalledWith("edit-Agent-1", "applied");
    },
  );

  it.each(["Accept", "Accept All"])(
    "leaves an ambiguous edit pending with %s after another copy was added",
    (button) => {
      const copy = { ...agent("Agent-1"), id: "Agent-copy" };
      useFlowStore.setState({ nodes: [copy, agent("Agent-2")] });
      show("Agent-1", "Agent-2");
      act(() =>
        useFlowStore.setState({
          nodes: [copy, agent("Agent-2"), agent("Agent-1")],
        }),
      );
      fireEvent.click(
        screen.getByRole("button", {
          name: button === "Accept" ? "Accept" : /accept all/i,
        }),
      );
      expect(prompts()).toEqual({
        "Agent-copy": "Old",
        "Agent-1": "Old",
        "Agent-2": button === "Accept" ? "Old" : "New for Agent-2",
      });
      expect(onUpdateAction).not.toHaveBeenCalledWith(
        "edit-Agent-1",
        "applied",
      );
    },
  );

  it("does not call an edit applied when its component is gone", () => {
    show("Agent-3", "Agent-1");
    act(() => useFlowStore.getState().deleteNode("Agent-3"));
    fireEvent.click(screen.getByRole("button", { name: /accept all/i }));

    expect(prompts()).toEqual({
      "Agent-1": "New for Agent-1",
      "Agent-2": "Old",
    });
    expect(onUpdateAction.mock.calls).toEqual([["edit-Agent-1", "applied"]]);
    expect(useAlertStore.getState().errorData).toEqual({
      title: "The flow could not be updated.",
      list: ["Set system_prompt on Agent-3"],
    });
  });

  it("goes to the next edit only after it applied this one", () => {
    show("Agent-3", "Agent-2", "Agent-1");
    const accept = () =>
      fireEvent.click(screen.getByRole("button", { name: "Accept" }));

    accept();
    expect(screen.getByText("Set system_prompt on Agent-2")).toBeVisible();
    act(() => useFlowStore.getState().deleteNode("Agent-2"));
    accept();
    expect(screen.getByText("Set system_prompt on Agent-2")).toBeVisible();
  });

  it("unfreezes the component, so that the new value is used", () => {
    useFlowStore.setState({ nodes: [agent("Agent-1", true)] });
    show("Agent-1");
    fireEvent.click(screen.getByRole("button", { name: "Accept" }));

    expect(nodeOf("Agent-1")?.frozen).toBe(false);
  });
});

describe("FlowEditCarousel — hooks order (crash regression)", () => {
  // Bug: `if (!current) return null` ran BEFORE the useCallback hooks.
  // `actions` grows incrementally as edit_field SSE events land, so the
  // card first renders with 0 actions (early-return, 0 hooks) then with
  // N actions (hooks run) — React: "Rendered more hooks than during the
  // previous render", crashing the panel mid-stream.
  it("should_not_crash_when_actions_grow_from_empty_to_populated", () => {
    const { rerender } = render(
      <FlowEditCarousel actions={[]} onUpdateAction={jest.fn()} />,
    );

    expect(() =>
      rerender(
        <FlowEditCarousel
          actions={[makeAction(SHORT)]}
          onUpdateAction={jest.fn()}
        />,
      ),
    ).not.toThrow();

    expect(screen.getByText(SHORT)).toBeInTheDocument();
  });
});

describe("FlowEditCard — long description collapsing", () => {
  it("should_show_short_description_without_a_toggle", () => {
    renderCard(SHORT);
    expect(screen.getByText(SHORT)).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /show more/i })).toBeNull();
    expect(screen.queryByRole("button", { name: /show less/i })).toBeNull();
  });

  it("should_collapse_long_description_and_offer_show_more", () => {
    renderCard(LONG);
    // Full text stays in the DOM (CSS clamps it visually) so nothing is lost.
    expect(screen.getByText(LONG)).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /show more/i }),
    ).toBeInTheDocument();
  });

  it("should_toggle_between_show_more_and_show_less", () => {
    renderCard(LONG);
    const moreBtn = screen.getByRole("button", { name: /show more/i });

    fireEvent.click(moreBtn);
    expect(
      screen.getByRole("button", { name: /show less/i }),
    ).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /show more/i })).toBeNull();

    fireEvent.click(screen.getByRole("button", { name: /show less/i }));
    expect(
      screen.getByRole("button", { name: /show more/i }),
    ).toBeInTheDocument();
  });
});
