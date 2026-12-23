import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { axe } from "@/utils/a11y-test";
import StructuredValueTree, { type ValueAnnotation } from "..";

const row = (container: HTMLElement, path: string) =>
  container.querySelector<HTMLElement>(`[data-value-path='${path}']`);

describe("StructuredValueTree", () => {
  describe("presentation", () => {
    it("labels the root and uses the default test id", () => {
      render(<StructuredValueTree value={{ a: 1 }} rootLabel="Outputs" />);

      const tree = screen.getByTestId("structured-value-tree");
      expect(within(tree).getByText("Outputs")).toBeInTheDocument();
      expect(within(tree).getByText("1 field")).toBeInTheDocument();
    });

    it("shows primitive types without dropping false, zero, null, or empty values", () => {
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{
            text: "Hello",
            enabled: false,
            count: 0,
            absent: null,
            empty: "",
            object: {},
            array: [],
          }}
        />,
      );

      expect(screen.getByText('"Hello"')).toBeInTheDocument();
      expect(screen.getByText("false")).toBeInTheDocument();
      expect(screen.getByText("0")).toBeInTheDocument();
      expect(screen.getByText("null", { exact: true })).toBeInTheDocument();
      expect(screen.getByText('""')).toBeInTheDocument();
      expect(screen.getByText("{}")).toBeInTheDocument();
      expect(screen.getByText("[]")).toBeInTheDocument();
      expect(screen.getAllByText("Text", { exact: true })).toHaveLength(2);
      expect(screen.getByText("Boolean")).toBeInTheDocument();
      expect(screen.getByText("Number")).toBeInTheDocument();
      expect(screen.getByText("Null", { exact: true })).toBeInTheDocument();
    });

    it("marks empty text, arrays, and objects but not null, false, or zero", () => {
      const { container } = render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{
            empty: "",
            object: {},
            array: [],
            absent: null,
            enabled: false,
            count: 0,
          }}
        />,
      );

      expect(screen.getAllByTestId("structured-value-empty")).toHaveLength(3);
      for (const path of ["empty", "object", "array"]) {
        expect(
          within(row(container, path)!).getByText("Empty"),
        ).toBeInTheDocument();
      }
      for (const path of ["absent", "enabled", "count"]) {
        expect(within(row(container, path)!).queryByText("Empty")).toBeNull();
      }
    });

    it("marks an empty root value", () => {
      render(<StructuredValueTree rootLabel="Payload" value="" />);

      expect(screen.getByTestId("structured-value-empty")).toHaveTextContent(
        "Empty",
      );
    });

    it("expands objects and arrays without flattening their fields", async () => {
      const user = userEvent.setup();
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{ messages: [{ sender: "Alice", text: "Hello" }, 0] }}
        />,
      );
      expect(screen.queryByText('"Alice"')).not.toBeInTheDocument();

      await user.click(screen.getByText("messages", { exact: true }));
      await user.click(screen.getByText("[0]", { exact: true }));

      const messages = screen
        .getByText("messages", { exact: true })
        .closest("details")!;
      expect(within(messages).getByText("sender")).toBeInTheDocument();
      expect(within(messages).getByText('"Alice"')).toBeInTheDocument();
      expect(within(messages).getByText("[1]")).toBeInTheDocument();
      expect(within(messages).getByText("0")).toBeInTheDocument();
      expect(screen.getByText("2 items")).toBeInTheDocument();
    });

    it("keeps native collection controls reachable by keyboard", async () => {
      const user = userEvent.setup();
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{ data: { sender: "Alice" } }}
        />,
      );
      const data = screen
        .getByText("data", { exact: true })
        .closest("summary")!;

      await user.tab();
      await user.tab();

      expect(data).toHaveFocus();
    });

    it("removes nested values when a collection is collapsed", async () => {
      const user = userEvent.setup();
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{ data: { sender: "Alice" } }}
        />,
      );

      await user.click(screen.getByText("data", { exact: true }));
      expect(await screen.findByText('"Alice"')).toBeInTheDocument();
      await user.click(screen.getByText("data", { exact: true }));

      expect(screen.queryByText('"Alice"')).not.toBeInTheDocument();
    });

    it("pages through large objects without losing later fields", async () => {
      const user = userEvent.setup();
      const value = Object.fromEntries(
        Array.from({ length: 60 }, (_, index) => [`field${index}`, index]),
      );
      render(<StructuredValueTree rootLabel="Payload" value={value} />);
      expect(screen.getByText("field49")).toBeInTheDocument();
      expect(screen.queryByText("field59")).not.toBeInTheDocument();

      await user.click(screen.getByRole("button", { name: "Show 10 more" }));

      expect(screen.getByText("field59")).toBeInTheDocument();
      expect(screen.queryByRole("button", { name: /Show .* more/ })).toBeNull();
    });

    it("can render a deeply nested value without eagerly traversing it", () => {
      let value: Record<string, unknown> = { leaf: "Deep value" };
      for (let depth = 0; depth < 10_000; depth++) value = { child: value };

      render(<StructuredValueTree rootLabel="Payload" value={value} />);

      expect(screen.getByText("child")).toBeInTheDocument();
      expect(screen.queryByText('"Deep value"')).toBeNull();
    });

    it("renders arbitrary field names and values as text", () => {
      const value = JSON.parse(
        '{"__proto__":"kept","":"empty key","<img src=x onerror=alert(1)>":"<script>alert(1)</script>"}',
      );
      const { container } = render(
        <StructuredValueTree rootLabel="Payload" value={value} />,
      );

      expect(screen.getByText("__proto__")).toBeInTheDocument();
      expect(screen.getByText('""')).toBeInTheDocument();
      expect(
        screen.getByText("<img src=x onerror=alert(1)>"),
      ).toBeInTheDocument();
      expect(
        screen.getByText('"<script>alert(1)</script>"'),
      ).toBeInTheDocument();
      expect(container.querySelector("img, script")).toBeNull();
    });

    it("keeps a long string available without truncating its value", () => {
      const text = "x".repeat(10_000);
      render(<StructuredValueTree rootLabel="Payload" value={{ text }} />);

      expect(screen.getByText(JSON.stringify(text))).toBeInTheDocument();
    });

    it.each([null, undefined, false, 0, "", [], {}])(
      "handles an empty or scalar value %p",
      (value) => {
        render(<StructuredValueTree rootLabel="Payload" value={value} />);

        expect(
          screen.getByTestId("structured-value-tree"),
        ).not.toBeEmptyDOMElement();
      },
    );

    it("shows an unexpected missing value without crashing", () => {
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{ value: undefined }}
        />,
      );

      expect(screen.getByText("undefined")).toBeInTheDocument();
    });

    it("opens collections up to the requested depth", () => {
      const value = { data: { user: { name: "Ada" } } };
      const { rerender } = render(
        <StructuredValueTree
          rootLabel="Payload"
          value={value}
          defaultExpandDepth={2}
        />,
      );
      expect(screen.getByText("user")).toBeInTheDocument();
      expect(screen.queryByText('"Ada"')).toBeNull();

      rerender(
        <StructuredValueTree
          key="collapsed"
          rootLabel="Payload"
          value={value}
          defaultExpandDepth={0}
        />,
      );
      expect(screen.queryByText("data")).toBeNull();
    });
  });

  describe("paths", () => {
    it("gives every rendered row a stable, readable path", async () => {
      const user = userEvent.setup();
      const { container } = render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{
            data: { items: [{ id: "a1" }] },
            headers: { "x-request-id": "r1" },
          }}
        />,
      );

      await user.click(screen.getByText("data", { exact: true }));
      await user.click(screen.getByText("items", { exact: true }));
      await user.click(screen.getByText("[0]", { exact: true }));
      await user.click(screen.getByText("headers", { exact: true }));

      expect(row(container, "")).toHaveTextContent("Payload");
      expect(row(container, "data.items[0].id")).toHaveTextContent('"a1"');
      expect(row(container, 'headers["x-request-id"]')).toHaveTextContent(
        '"r1"',
      );
    });
  });

  describe("annotations", () => {
    it("shows a redacted value as a badge and never as text", () => {
      const { container } = render(
        <StructuredValueTree
          rootLabel="Inputs"
          value={{ api_key: null, token: "sk-should-not-render", model: "m" }}
          annotations={[
            { path: ["api_key"], kind: "redacted" },
            { path: ["token"], kind: "redacted" },
          ]}
        />,
      );

      const apiKey = row(container, "api_key")!;
      expect(within(apiKey).getByText("Redacted")).toBeInTheDocument();
      expect(within(apiKey).queryByText("null")).toBeNull();
      expect(within(apiKey).queryByText("Null")).toBeNull();
      expect(screen.queryByText(/sk-should-not-render/)).toBeNull();
      expect(screen.getAllByTestId("structured-value-redacted")).toHaveLength(
        2,
      );
      expect(screen.getByText('"m"')).toBeInTheDocument();
    });

    it("does not open a redacted collection", () => {
      render(
        <StructuredValueTree
          rootLabel="Inputs"
          value={{ headers: { Authorization: "Bearer secret" }, model: "m" }}
          annotations={[{ path: ["headers"], kind: "redacted" }]}
        />,
      );

      expect(screen.getByText("Redacted")).toBeInTheDocument();
      expect(screen.queryByText("Authorization")).toBeNull();
      expect(screen.queryByText(/Bearer secret/)).toBeNull();
      expect(screen.queryByText("1 field")).toBeNull();
    });

    it("can redact the root value", () => {
      render(
        <StructuredValueTree
          rootLabel="Outputs"
          value="hidden"
          annotations={[{ path: [], kind: "redacted" }]}
        />,
      );

      expect(screen.getByText("Redacted")).toBeInTheDocument();
      expect(screen.queryByText('"hidden"')).toBeNull();
    });

    it("shows a truncated value with its original length", async () => {
      const user = userEvent.setup();
      const { container } = render(
        <StructuredValueTree
          rootLabel="Outputs"
          value={{ text: "abc", rows: [1, 2], blob: "x", one: "y" }}
          annotations={[
            { path: ["text"], kind: "truncated", original_length: 10000 },
            { path: ["rows"], kind: "truncated", original_length: 5000 },
            { path: ["blob"], kind: "truncated" },
            { path: ["one"], kind: "truncated", original_length: 1 },
          ]}
        />,
      );

      const text = row(container, "text")!;
      expect(within(text).getByText('"abc"')).toBeInTheDocument();
      expect(
        within(text).getByText("Truncated from 10000 characters"),
      ).toBeInTheDocument();
      expect(
        within(row(container, "blob")!).getByText("Truncated"),
      ).toBeInTheDocument();
      expect(
        within(row(container, "one")!).getByText("Truncated from 1 character"),
      ).toBeInTheDocument();
      const rows = row(container, "rows")!;
      expect(within(rows).getByText("2 items")).toBeInTheDocument();
      expect(
        within(rows).getByText("Truncated from 5000 items"),
      ).toBeInTheDocument();

      await user.click(within(rows).getByText("rows", { exact: true }));
      expect(within(rows).getByText("[1]")).toBeInTheDocument();
    });

    it("marks a value that could not be serialized", () => {
      const { container } = render(
        <StructuredValueTree
          rootLabel="Outputs"
          value={{ missing: null, stand_in: "<object at 0x1>" }}
          annotations={[
            { path: ["missing"], kind: "unserializable" },
            { path: ["stand_in"], kind: "unserializable" },
          ]}
        />,
      );

      const missing = row(container, "missing")!;
      expect(within(missing).getByText("Not serializable")).toBeInTheDocument();
      expect(within(missing).queryByText("null")).toBeNull();
      const standIn = row(container, "stand_in")!;
      expect(within(standIn).getByText("Not serializable")).toBeInTheDocument();
      expect(
        within(standIn).getByText('"<object at 0x1>"'),
      ).toBeInTheDocument();
    });

    it("matches annotations by key type, not by text", () => {
      const { container } = render(
        <StructuredValueTree
          rootLabel="Outputs"
          value={{ "0": "object key", list: ["first item"] }}
          defaultExpandDepth={2}
          annotations={[{ path: ["list", 0], kind: "redacted" }]}
        />,
      );

      expect(
        within(row(container, '["0"]')!).getByText('"object key"'),
      ).toBeInTheDocument();
      expect(
        within(row(container, "list[0]")!).getByText("Redacted"),
      ).toBeInTheDocument();
      expect(screen.queryByText('"first item"')).toBeNull();
    });

    it("treats marker-like data as ordinary values", () => {
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{
            token: "[REDACTED]",
            note: { kind: "redacted", path: [] },
          }}
          defaultExpandDepth={2}
        />,
      );

      expect(screen.getByText('"[REDACTED]"')).toBeInTheDocument();
      expect(screen.getByText('"redacted"')).toBeInTheDocument();
      expect(screen.queryByTestId("structured-value-redacted")).toBeNull();
    });
  });

  describe("selection", () => {
    const value = { data: { items: [{ id: "a1" }, { id: "a2" }] }, ok: true };

    it("offers no selection controls by default", () => {
      render(<StructuredValueTree rootLabel="Payload" value={value} />);

      expect(screen.queryByTestId("structured-value-select")).toBeNull();
    });

    it("reports the path, value, and annotations of the chosen row", async () => {
      const user = userEvent.setup();
      const onSelectPath = jest.fn();
      const annotations: ValueAnnotation[] = [
        { path: ["data", "items", 1, "id"], kind: "truncated" },
      ];
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={value}
          annotations={annotations}
          onSelectPath={onSelectPath}
        />,
      );

      await user.click(screen.getByRole("button", { name: "Select ok" }));
      expect(onSelectPath).toHaveBeenLastCalledWith(["ok"], true, []);

      await user.click(screen.getByText("data", { exact: true }));
      await user.click(screen.getByText("items", { exact: true }));
      await user.click(screen.getByText("[1]", { exact: true }));
      await user.click(
        screen.getByRole("button", { name: "Select data.items[1].id" }),
      );
      expect(onSelectPath).toHaveBeenLastCalledWith(
        ["data", "items", 1, "id"],
        "a2",
        annotations,
      );

      await user.click(
        screen.getByRole("button", { name: "Select data.items" }),
      );
      expect(onSelectPath).toHaveBeenLastCalledWith(
        ["data", "items"],
        value.data.items,
        [],
      );
    });

    it("selects the root by its label", async () => {
      const user = userEvent.setup();
      const onSelectPath = jest.fn();
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={value}
          onSelectPath={onSelectPath}
        />,
      );

      await user.click(screen.getByRole("button", { name: "Select Payload" }));

      expect(onSelectPath).toHaveBeenCalledWith([], value, []);
    });

    it("selects with the keyboard without toggling the collection", async () => {
      const user = userEvent.setup();
      const onSelectPath = jest.fn();
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={value}
          onSelectPath={onSelectPath}
        />,
      );
      const data = screen
        .getByText("data", { exact: true })
        .closest("details")!;

      screen.getByRole("button", { name: "Select data" }).focus();
      await user.keyboard("{Enter}");

      expect(onSelectPath).toHaveBeenCalledWith(["data"], value.data, []);
      expect(data).not.toHaveAttribute("open");
    });

    it("highlights the selected row and opens its ancestors", () => {
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={value}
          onSelectPath={jest.fn()}
          selectedPath={["data", "items", 1, "id"]}
        />,
      );

      expect(
        screen.getByRole("button", {
          name: "Select data.items[1].id",
          pressed: true,
        }),
      ).toBeInTheDocument();
      expect(screen.getByText('"a2"')).toBeInTheDocument();
      expect(screen.getAllByRole("button", { pressed: true })).toHaveLength(1);
      // Siblings of the selected path stay collapsed.
      expect(screen.queryByText('"a1"')).toBeNull();
    });

    it("shows a selected item past the first page", () => {
      const items = Array.from({ length: 200 }, (_, index) => `item ${index}`);
      render(
        <StructuredValueTree
          rootLabel="Payload"
          value={{ items }}
          onSelectPath={jest.fn()}
          selectedPath={["items", 101]}
        />,
      );

      expect(screen.getByText('"item 101"')).toBeInTheDocument();
      expect(
        screen.getByRole("button", {
          name: "Select items[101]",
          pressed: true,
        }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: "Show 50 more" }),
      ).toBeInTheDocument();
    });
  });

  it("does not introduce accessibility violations", async () => {
    const user = userEvent.setup();
    const { container } = render(
      <StructuredValueTree
        rootLabel="Payload"
        value={{
          data: { text: "Hello", token: null },
          values: [0, false, null, ""],
          long: "abc",
        }}
        annotations={[
          { path: ["data", "token"], kind: "redacted" },
          { path: ["long"], kind: "truncated", original_length: 9000 },
        ]}
        onSelectPath={jest.fn()}
        selectedPath={["data", "text"]}
      />,
    );
    await user.click(screen.getByText("values", { exact: true }));

    expect(await axe(container)).toHaveNoViolations();
  });
});
