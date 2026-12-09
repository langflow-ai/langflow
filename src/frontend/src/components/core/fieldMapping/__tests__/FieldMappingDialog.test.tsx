import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useFieldMappingStore } from "@/stores/fieldMappingStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type { EdgeType } from "@/types/flow";
import type { FlowPoolType } from "@/types/zustand/flow";
import {
  connectionTo,
  flowPoolWith,
  mappedEdge,
  SAMPLE_EVENT,
  sourceNode,
  type TargetFieldName,
  targetNode,
} from "@/utils/__tests__/field-mapping-fixtures";
import { axe } from "@/utils/a11y-test";
import FieldMappingDialog from "../FieldMappingDialog";

jest.mock("@/customization/utils/analytics", () => ({
  track: jest.fn(),
}));

const onConnect = jest.fn();
const setEdges = jest.fn();
const deleteEdge = jest.fn();
const takeSnapshot = jest.fn();

function setCanvas({
  edges = [],
  flowPool = {},
}: {
  edges?: EdgeType[];
  flowPool?: FlowPoolType;
} = {}) {
  useFlowStore.setState({
    nodes: [sourceNode(), targetNode()],
    edges,
    flowPool,
    onConnect,
    setEdges,
    deleteEdge,
  });
}

function openCreate(field: TargetFieldName = "to_number") {
  const connection = connectionTo(field);
  act(() =>
    useFieldMappingStore
      .getState()
      .openFieldMapping({ mode: "create", connection }),
  );
  return connection;
}

function openEdit(edgeId = "edge-1") {
  act(() =>
    useFieldMappingStore.getState().openFieldMapping({ mode: "edit", edgeId }),
  );
}

/** Applies the updater the dialog passed to `setEdges`. */
const edgesAfterUpdate = (edges: EdgeType[]): EdgeType[] => {
  const update = setEdges.mock.calls.at(-1)?.[0];
  return typeof update === "function" ? update(edges) : update;
};

const pathInput = () => screen.getByLabelText("Field path");
const saveButton = () => screen.getByTestId("field-mapping-save");

beforeEach(() => {
  jest.clearAllMocks();
  useFieldMappingStore.setState({ request: null });
  useFlowsManagerStore.setState({ takeSnapshot });
});

describe("FieldMappingDialog", () => {
  it("renders nothing while no mapping is requested", () => {
    setCanvas();
    render(<FieldMappingDialog />);

    expect(screen.queryByTestId("field-mapping-dialog")).toBeNull();
  });

  it("maps a field picked from the latest output with the keyboard", async () => {
    const user = userEvent.setup();
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<FieldMappingDialog />);
    const connection = openCreate();

    expect(
      screen.getByRole("dialog", { name: "Map a field" }),
    ).toHaveAccessibleDescription(
      "Choose one field of the Data output of Webhook to pass to To number on Send SMS.",
    );
    expect(screen.getByTestId("field-mapping-sample-tree")).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();

    screen.getByRole("button", { name: "Select payload.data.from" }).focus();
    await user.keyboard("{Enter}");

    expect(pathInput()).toHaveValue("payload.data.from");
    expect(
      screen.getByTestId("field-mapping-preview-sample"),
    ).toHaveTextContent('"+15551234"');
    expect(
      screen.getByTestId("field-mapping-preview-result"),
    ).toHaveTextContent("Passed to To number as text");

    await user.click(saveButton());

    expect(takeSnapshot).toHaveBeenCalledTimes(1);
    expect(onConnect).toHaveBeenCalledWith(connection, {
      version: 1,
      path: ["payload", "data", "from"],
      onMissing: "error",
    });
    expect(useFieldMappingStore.getState().request).toBeNull();
  });

  it("asks for a field inside the output when the whole output is selected", async () => {
    const user = userEvent.setup();
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<FieldMappingDialog />);
    openCreate();

    await user.click(screen.getByRole("button", { name: "Select Data" }));

    expect(screen.getByRole("alert")).toHaveTextContent(
      "Choose a field inside the output, not the whole output.",
    );
    expect(saveButton()).toBeDisabled();
  });

  it("takes a typed path when the source has not run", async () => {
    const user = userEvent.setup();
    setCanvas();
    render(<FieldMappingDialog />);
    const connection = openCreate("retries");

    expect(screen.getByTestId("field-mapping-no-sample")).toHaveTextContent(
      "Webhook has no output on the canvas yet.",
    );

    await user.type(pathInput(), "payload.items.0");
    expect(screen.getByRole("alert")).toHaveTextContent(
      "Use brackets for a list item",
    );
    expect(pathInput()).toHaveAttribute("aria-invalid", "true");
    expect(saveButton()).toBeDisabled();

    await user.clear(pathInput());
    await user.type(pathInput(), "payload.count{Enter}");

    expect(onConnect).toHaveBeenCalledWith(connection, {
      version: 1,
      path: ["payload", "count"],
      onMissing: "error",
    });
  });

  it("warns without blocking when the latest output lacks the field", async () => {
    const user = userEvent.setup();
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<FieldMappingDialog />);
    openCreate();

    await user.type(pathInput(), "payload.data.cc");

    expect(
      screen.getByTestId("field-mapping-warning-missing"),
    ).toHaveTextContent("The latest output has no payload.data.cc.");
    expect(saveButton()).toBeEnabled();
  });

  it("warns when a value can't become the input's type", async () => {
    const user = userEvent.setup();
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<FieldMappingDialog />);
    openCreate("retries");

    await user.type(pathInput(), "payload.data.body");

    expect(
      screen.getByTestId("field-mapping-warning-incompatible"),
    ).toHaveTextContent("can't become a whole number");
    expect(saveButton()).toBeEnabled();
  });

  it("notes that an object reaches a text input as JSON text", async () => {
    const user = userEvent.setup();
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<FieldMappingDialog />);
    openCreate();

    await user.type(pathInput(), "payload.data");

    expect(
      screen.getByTestId("field-mapping-warning-json-text"),
    ).toBeInTheDocument();
  });

  it("picks a list item by number or as the last item", async () => {
    const user = userEvent.setup();
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<FieldMappingDialog />);
    openCreate();

    await user.type(pathInput(), "payload.items[[0].id");
    const index = screen.getByLabelText("Item of payload.items");
    expect(index).toHaveValue(0);

    fireEvent.change(index, { target: { value: "1" } });
    expect(pathInput()).toHaveValue("payload.items[1].id");

    await user.click(screen.getByLabelText("Last item"));
    expect(pathInput()).toHaveValue("payload.items[-1].id");
    expect(screen.getByLabelText("Item of payload.items")).toBeDisabled();
    expect(
      screen.getByTestId("field-mapping-preview-sample"),
    ).toHaveTextContent('"last"');
  });

  it("saves the choice to use the field's own value when the field is missing", async () => {
    const user = userEvent.setup();
    setCanvas();
    render(<FieldMappingDialog />);
    const connection = openCreate();

    await user.type(pathInput(), "payload.data.from");
    await user.click(screen.getByLabelText("Use this field's value"));
    await user.click(saveButton());

    expect(onConnect).toHaveBeenCalledWith(connection, {
      version: 1,
      path: ["payload", "data", "from"],
      onMissing: "default",
    });
  });

  it("can't fall back to a field that loads a global variable", () => {
    setCanvas();
    render(<FieldMappingDialog />);
    openCreate("sender");

    expect(screen.getByLabelText("Use this field's value")).toBeDisabled();
    expect(
      screen.getByText(
        "Not available, because this field uses a global variable.",
      ),
    ).toBeInTheDocument();
  });

  it("cancels without adding an edge", async () => {
    const user = userEvent.setup();
    setCanvas();
    render(<FieldMappingDialog />);
    openCreate();

    await user.click(screen.getByTestId("field-mapping-cancel"));

    expect(onConnect).not.toHaveBeenCalled();
    expect(takeSnapshot).not.toHaveBeenCalled();
    expect(useFieldMappingStore.getState().request).toBeNull();
  });

  describe("an edge whose end was moved to an input that needs a field", () => {
    const movedEdge = mappedEdge("payload", null, "moved");

    function openReplace() {
      const connection = connectionTo("to_number");
      act(() =>
        useFieldMappingStore.getState().openFieldMapping({
          mode: "create",
          connection,
          replaceEdgeId: movedEdge.id,
        }),
      );
      return connection;
    }

    it("swaps the old edge for the mapped one after one snapshot", async () => {
      const user = userEvent.setup();
      const other = mappedEdge("retries", null, "other");
      setCanvas({ edges: [movedEdge, other] });
      render(<FieldMappingDialog />);
      const connection = openReplace();

      await user.type(pathInput(), "payload.data.from");
      await user.click(saveButton());

      expect(takeSnapshot).toHaveBeenCalledTimes(1);
      expect(takeSnapshot.mock.invocationCallOrder[0]).toBeLessThan(
        setEdges.mock.invocationCallOrder[0],
      );
      expect(setEdges).toHaveBeenCalledWith(expect.any(Function), {
        autoSave: false,
      });
      expect(edgesAfterUpdate([movedEdge, other])).toEqual([other]);
      expect(setEdges.mock.invocationCallOrder[0]).toBeLessThan(
        onConnect.mock.invocationCallOrder[0],
      );
      expect(onConnect).toHaveBeenCalledWith(connection, {
        version: 1,
        path: ["payload", "data", "from"],
        onMissing: "error",
      });
    });

    it("keeps the old edge when canceled", async () => {
      const user = userEvent.setup();
      setCanvas({ edges: [movedEdge] });
      render(<FieldMappingDialog />);
      openReplace();

      await user.click(screen.getByTestId("field-mapping-cancel"));

      expect(setEdges).not.toHaveBeenCalled();
      expect(onConnect).not.toHaveBeenCalled();
      expect(takeSnapshot).not.toHaveBeenCalled();
      expect(useFieldMappingStore.getState().request).toBeNull();
    });
  });

  describe("editing an edge", () => {
    it("changes the path of a mapped edge", async () => {
      const user = userEvent.setup();
      const edge = mappedEdge("to_number");
      setCanvas({ edges: [edge] });
      render(<FieldMappingDialog />);
      openEdit();

      expect(
        screen.getByRole("dialog", { name: "Edit field mapping" }),
      ).toBeInTheDocument();
      expect(pathInput()).toHaveValue("payload.data.from");
      // Its types don't match, so the edge can't pass the whole output.
      expect(screen.queryByTestId("field-mapping-use-whole-output")).toBeNull();

      await user.clear(pathInput());
      await user.type(pathInput(), "payload.data.to");
      await user.click(saveButton());

      expect(takeSnapshot).toHaveBeenCalled();
      const [updated] = edgesAfterUpdate([edge]);
      expect(updated.id).toBe(edge.id);
      expect(updated.data?.fieldMapping).toEqual({
        version: 1,
        path: ["payload", "data", "to"],
        onMissing: "error",
      });
    });

    it("goes back to the whole output where the types match", async () => {
      const user = userEvent.setup();
      const edge = mappedEdge("payload");
      setCanvas({ edges: [edge] });
      render(<FieldMappingDialog />);
      openEdit();

      await user.click(screen.getByTestId("field-mapping-use-whole-output"));

      expect(takeSnapshot).toHaveBeenCalled();
      const [updated] = edgesAfterUpdate([edge]);
      expect(updated.data).not.toHaveProperty("fieldMapping");
      expect(useFieldMappingStore.getState().request).toBeNull();
    });

    it("removes the connection", async () => {
      const user = userEvent.setup();
      setCanvas({ edges: [mappedEdge("to_number")] });
      render(<FieldMappingDialog />);
      openEdit();

      await user.click(screen.getByTestId("field-mapping-remove-connection"));

      expect(deleteEdge).toHaveBeenCalledWith("edge-1");
      expect(useFieldMappingStore.getState().request).toBeNull();
    });

    it("maps a field on an edge that passes the whole output", async () => {
      const user = userEvent.setup();
      const edge = mappedEdge("payload", null);
      setCanvas({ edges: [edge] });
      render(<FieldMappingDialog />);
      openEdit();

      expect(
        screen.getByRole("dialog", { name: "Map a field" }),
      ).toBeInTheDocument();
      expect(screen.queryByTestId("field-mapping-use-whole-output")).toBeNull();

      await user.type(pathInput(), "payload.data");
      await user.click(saveButton());

      const [updated] = edgesAfterUpdate([edge]);
      expect(updated.data?.fieldMapping).toEqual({
        version: 1,
        path: ["payload", "data"],
        onMissing: "error",
      });
    });

    it("keeps a saved fallback choice", () => {
      setCanvas({
        edges: [
          mappedEdge("to_number", {
            version: 1,
            path: ["a"],
            onMissing: "default",
          }),
        ],
      });
      render(<FieldMappingDialog />);
      openEdit();

      expect(screen.getByLabelText("Use this field's value")).toBeChecked();
    });

    it("closes when the edge is gone", () => {
      setCanvas();
      render(<FieldMappingDialog />);
      openEdit("missing-edge");

      expect(screen.queryByTestId("field-mapping-dialog")).toBeNull();
      expect(useFieldMappingStore.getState().request).toBeNull();
    });
  });
});

describe("FieldMappingDialog accessibility", () => {
  it("has no axe violations with a sample and a warning", async () => {
    const user = userEvent.setup();
    setCanvas({ flowPool: flowPoolWith(SAMPLE_EVENT) });
    render(<FieldMappingDialog />);
    openCreate("retries");
    await user.type(pathInput(), "payload.data.body");

    expect(
      await axe(screen.getByTestId("field-mapping-dialog")),
    ).toHaveNoViolations();
  });
});
