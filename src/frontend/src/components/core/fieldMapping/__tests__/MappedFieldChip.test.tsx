import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import type { EdgeType, FlowType } from "@/types/flow";
import type { FlowPoolType } from "@/types/zustand/flow";
import {
  flowPoolWith,
  mappedEdge,
  SAMPLE_EVENT,
  sourceNode,
  TARGET_ID,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { axe } from "@/utils/a11y-test";
import EdgeFieldMappingLabel from "../EdgeFieldMappingLabel";
import MappedFieldChip from "../MappedFieldChip";
import { useFieldMappingDetails } from "../use-field-mapping-details";

function setCanvas({
  edges = [mappedEdge("to_number")],
  flowPool = {},
  locked = false,
}: {
  edges?: EdgeType[];
  flowPool?: FlowPoolType;
  locked?: boolean;
} = {}) {
  useFlowStore.setState({
    nodes: [sourceNode(), targetNode()],
    edges,
    flowPool,
    currentFlow: locked
      ? ({ id: "flow-1", locked: true } as FlowType)
      : undefined,
  });
}

const DESCRIPTION =
  "Receives payload.data.from from the Data output of Webhook.";

beforeEach(() => {
  useFieldMappingStore.setState({ request: null });
});

describe("MappedFieldChip", () => {
  it("shows the source, output, and path, and opens the picker", async () => {
    const user = userEvent.setup();
    setCanvas();
    render(<MappedFieldChip nodeId={TARGET_ID} fieldName="to_number" />);

    const chip = screen.getByRole("button", {
      name: `${DESCRIPTION} Edit field mapping.`,
    });
    expect(chip).toHaveTextContent("Webhook · Data");
    expect(chip).toHaveTextContent("payload.data.from");
    expect(chip).toHaveAttribute("data-warning", "noSample");

    await user.click(chip);

    expect(useFieldMappingStore.getState().request).toEqual({
      mode: "edit",
      edgeId: "edge-1",
    });
  });

  it("renders nothing for a field without a mapped edge", () => {
    setCanvas({ edges: [mappedEdge("to_number", null)] });
    const { container } = render(
      <MappedFieldChip nodeId={TARGET_ID} fieldName="to_number" />,
    );

    expect(container).toBeEmptyDOMElement();
  });

  it("warns when the latest output has no such field", () => {
    setCanvas({ flowPool: flowPoolWith({ payload: { data: {} } }) });
    render(<MappedFieldChip nodeId={TARGET_ID} fieldName="to_number" />);

    const chip = screen.getByTestId("field-mapping-chip-to_number");
    expect(chip).toHaveAttribute("data-warning", "missing");
    expect(chip).toHaveAccessibleName(
      `${DESCRIPTION} The latest output has no such field. Edit field mapping.`,
    );
  });

  it("does not warn when the latest output has the field", () => {
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<MappedFieldChip nodeId={TARGET_ID} fieldName="to_number" />);

    expect(screen.getByTestId("field-mapping-chip-to_number")).toHaveAttribute(
      "data-warning",
      "ok",
    );
    expect(
      screen.getByTestId("field-mapping-chip-to_number"),
    ).toHaveAccessibleName(`${DESCRIPTION} Edit field mapping.`);
  });

  it("can't be edited on a locked flow", () => {
    setCanvas({ locked: true });
    render(<MappedFieldChip nodeId={TARGET_ID} fieldName="to_number" />);

    const chip = screen.getByTestId("field-mapping-chip-to_number");
    expect(chip).toBeDisabled();
    expect(chip).toHaveAccessibleName(DESCRIPTION);
  });

  it("has no axe violations", async () => {
    setCanvas({ flowPool: flowPoolWith({ payload: {} }) });
    const { container } = render(
      <MappedFieldChip nodeId={TARGET_ID} fieldName="to_number" />,
    );

    expect(await axe(container)).toHaveNoViolations();
  });
});

function Label({ locked = false }: { locked?: boolean }) {
  const details = useFieldMappingDetails(useFlowStore.getState().edges[0]);
  return details ? (
    <EdgeFieldMappingLabel
      edgeId="edge-1"
      details={details}
      isLocked={locked}
      x={10}
      y={20}
    />
  ) : null;
}

describe("EdgeFieldMappingLabel", () => {
  it("shows a long path by its end and opens the picker", async () => {
    const user = userEvent.setup();
    setCanvas({
      edges: [
        mappedEdge("to_number", {
          version: 1,
          path: ["payload", "deeply", "nested", "items", 0, "phone"],
        }),
      ],
    });
    render(<Label />);

    const button = screen.getByTestId("edge-field-mapping-label-button");
    expect(button).toHaveTextContent("…[0].phone");
    expect(button).toHaveAccessibleName(
      "Receives payload.deeply.nested.items[0].phone from the Data output of Webhook. Edit field mapping.",
    );
    expect(screen.getByTestId("edge-field-mapping-label")).toHaveStyle({
      transform: "translate(-50%, -50%) translate(10px, 20px)",
    });

    await user.click(button);

    expect(useFieldMappingStore.getState().request).toEqual({
      mode: "edit",
      edgeId: "edge-1",
    });
  });

  it("can't be edited on a locked flow", () => {
    setCanvas();
    render(<Label locked />);

    expect(
      screen.getByTestId("edge-field-mapping-label-button"),
    ).toBeDisabled();
  });
});
