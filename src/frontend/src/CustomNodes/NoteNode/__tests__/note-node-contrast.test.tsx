/**
 * Regression test for IBM Equal Access `text_contrast_sufficient` violation:
 * preset-colored note backgrounds (amber/rose/lime/blue/neutral) previously fell
 * back to `text-muted-foreground` in light mode with no override, which fails
 * WCAG AA contrast against light pastel backgrounds (e.g. 3.98:1 on amber vs the
 * 4.5:1 required). The fix adds a `text-foreground` override for presets in light
 * mode, alongside the pre-existing `dark:` overrides.
 */
import { render, screen } from "@testing-library/react";
import { TooltipProvider } from "@/components/ui/tooltip";
import { COLOR_OPTIONS } from "@/constants/constants";
import useRevisionPlaybackStore from "@/stores/revisionPlaybackStore";
import type { NoteDataType, NoteNodeType } from "@/types/flow";
import type { RecordedOperation } from "@/types/flow/revision";
import { buildHistoryTimeline } from "@/utils/flow-operations/history";
import NoteNode from "../index";

jest.mock("@xyflow/react", () => ({
  NodeResizer: () => null,
}));

jest.mock("@/contexts/permissionsContext", () => ({
  useIsFlowReadOnly: () => false,
}));

jest.mock("@/controllers/API/queries/flows/use-get-note-translations", () => ({
  useGetNoteTranslationsQuery: () => ({ data: undefined }),
}));

jest.mock("@/stores/flowStore", () => ({
  __esModule: true,
  default: (selector: (state: Record<string, unknown>) => unknown) =>
    selector({
      currentFlow: { id: "flow-1", data: { nodes: [] } },
      setNode: jest.fn(),
    }),
  syncNoteTranslations: jest.fn(),
}));

jest.mock("../NoteToolbarComponent", () => ({
  __esModule: true,
  default: () => null,
}));

let lastNodeDescriptionProps: Record<string, unknown> = {};
jest.mock("../../GenericNode/components/NodeDescription", () => ({
  __esModule: true,
  default: (props: Record<string, unknown>) => {
    lastNodeDescriptionProps = props;
    return null;
  },
}));

describe("NoteNode text contrast on preset backgrounds", () => {
  beforeEach(() => {
    lastNodeDescriptionProps = {};
  });

  Object.keys(COLOR_OPTIONS)
    .filter((color) => COLOR_OPTIONS[color] !== null)
    .forEach((color) => {
      it(`applies a light-mode text-foreground override for the "${color}" preset`, () => {
        const data = {
          id: "note-1",
          node: {
            description: "Some note text",
            template: { backgroundColor: color },
          },
        } as unknown as NoteDataType;

        render(<NoteNode data={data} />);

        expect(lastNodeDescriptionProps.inputClassName).toContain(
          "text-foreground",
        );
        expect(lastNodeDescriptionProps.mdClassName).toContain(
          "text-foreground",
        );
        // Dark-mode override must be preserved alongside the new light-mode fix.
        expect(lastNodeDescriptionProps.inputClassName).toContain(
          "dark:text-background",
        );
        expect(lastNodeDescriptionProps.mdClassName).toContain(
          "dark:!text-background",
        );
      });
    });

  it("leaves the transparent/no-background preset without a forced text color", () => {
    const data = {
      id: "note-1",
      node: {
        description: "Some note text",
        template: { backgroundColor: "transparent" },
      },
    } as unknown as NoteDataType;

    render(<NoteNode data={data} />);

    expect(lastNodeDescriptionProps.inputClassName).not.toContain(
      "text-foreground",
    );
  });
});

describe("NoteNode history highlights", () => {
  const data: NoteDataType = {
    id: "note-1",
    type: "note",
    node: {
      description: "Note",
      display_name: "",
      documentation: "",
      template: {},
    },
  };
  const node: NoteNodeType = {
    id: data.id,
    type: "noteNode",
    position: { x: 0, y: 0 },
    data,
  };
  const actor = { id: "author", username: "Note author" };

  afterEach(() =>
    useRevisionPlaybackStore.setState({ timeline: null, revision: null }),
  );

  it.each([
    ["added", { type: "add_nodes", nodes: [node] }, []],
    [
      "edited",
      {
        type: "update_nodes",
        updates: [
          {
            id: data.id,
            op: "set_field",
            path: ["data", "node", "description"],
            value: "Edited",
          },
        ],
      },
      [node],
    ],
  ] as const)(
    "shows authorship when a note was %s",
    (change, operation, nodes) => {
      const recorded: RecordedOperation = {
        revision: 1,
        actor,
        request_id: "request",
        operation,
      };
      const timeline = buildHistoryTimeline({
        flowId: "flow-1",
        baseRevision: 0,
        base: { nodes: [...nodes], edges: [] },
        entries: [
          {
            id: "entry",
            start_revision: 1,
            end_revision: 1,
            created_at: null,
            actors: [actor],
            request_ids: ["request"],
            versions: [],
            operations: [recorded],
          },
        ],
      });
      useRevisionPlaybackStore.setState({ timeline, revision: 1 });

      render(
        <TooltipProvider>
          <NoteNode data={data} />
        </TooltipProvider>,
      );

      expect(screen.getByTestId("note_node")).toHaveAttribute(
        "data-history-change",
        change,
      );
      expect(screen.getByText(actor.username)).toBeVisible();
    },
  );
});
