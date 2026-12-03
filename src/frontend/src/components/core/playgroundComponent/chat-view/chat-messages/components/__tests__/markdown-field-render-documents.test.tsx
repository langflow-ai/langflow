import { render, screen } from "@testing-library/react";
import { MarkdownField as IOModalMarkdownField } from "@/modals/IOModal/components/chatView/chatMessage/components/edit-message";
import { MarkdownField as PlaygroundMarkdownField } from "../edit-message";

/**
 * `render_documents` is an opt-OUT flag, and the two chat transcripts have a
 * `MarkdownField` each. One suite for both: the rule is the same in both
 * places, and a copy per file is a rule that can drift in one of them.
 */
jest.mock("@/components/core/sanitizedMarkdown", () => ({
  SanitizedMarkdown: ({ renderDocuments }: { renderDocuments?: boolean }) => (
    <div
      data-testid="sanitized-markdown"
      data-render-documents={String(renderDocuments)}
    />
  ),
}));

const fields = [
  ["playground", PlaygroundMarkdownField],
  ["IOModal", IOModalMarkdownField],
] as const;

describe.each(fields)("%s MarkdownField render_documents", (_name, Field) => {
  const props = {
    isEmpty: false,
    chatMessage: "```mermaid\ngraph TD;A-->B\n```",
    editedFlag: null,
  };

  const renderDocumentsOf = () =>
    screen
      .getByTestId("sanitized-markdown")
      .getAttribute("data-render-documents");

  it("should render documents when the flag is true", () => {
    render(
      <Field {...props} chat={{ properties: { render_documents: true } }} />,
    );

    expect(renderDocumentsOf()).toBe("true");
  });

  it("should fall back to source when the flag is explicitly false", () => {
    render(
      <Field {...props} chat={{ properties: { render_documents: false } }} />,
    );

    expect(renderDocumentsOf()).toBe("false");
  });

  it("should render documents when the flag is undefined", () => {
    render(
      <Field {...props} chat={{ properties: { allow_markdown: true } }} />,
    );

    expect(renderDocumentsOf()).toBe("true");
  });

  it("should render documents for a message with no properties at all", () => {
    render(<Field {...props} chat={{}} />);

    expect(renderDocumentsOf()).toBe("true");
  });
});
