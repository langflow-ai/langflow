jest.unmock("react-markdown");

import { render, screen } from "@testing-library/react";
import { SanitizedMarkdown } from "../index";

jest.mock("@/components/core/codeTabsComponent", () => () => null);
jest.mock("remark-gfm", () => () => {});

describe("chat math", () => {
  it("renders explicit double-dollar inline math", () => {
    const { container } = render(
      <SanitizedMarkdown chatMessage={"Result: $$x^2$$."} isEmpty={false} />,
    );
    expect(container.querySelector(".katex")).not.toBeNull();
    expect(container.querySelector("math")).not.toBeNull();
  });
  it("renders display equations", () => {
    const { container } = render(
      <SanitizedMarkdown
        chatMessage={"$$\n\\frac{1}{2}\n$$"}
        isEmpty={false}
      />,
    );
    expect(container.querySelector(".katex-display")).not.toBeNull();
  });
  it("leaves dollar amounts and inline code alone", () => {
    const { container } = render(
      <SanitizedMarkdown
        chatMessage={"Costs $5 and $10. `$$x$$`"}
        isEmpty={false}
      />,
    );
    expect(screen.getByText(/Costs \$5 and \$10/)).toBeInTheDocument();
    expect(container.querySelector("code")).toHaveTextContent("$$x$$");
    expect(container.querySelector(".katex")).toBeNull();
  });
  it("keeps raw HTML and TeX links untrusted", () => {
    const { container } = render(
      <SanitizedMarkdown
        chatMessage={
          '<img src="x" onerror="alert(1)"> $$\\href{javascript:alert(1)}{click}$$'
        }
        isEmpty={false}
      />,
    );
    expect(container.querySelector(".katex")).not.toBeNull();
    expect(container.querySelector(".katex a")).toBeNull();
    expect(container.querySelector("[onerror]")).toBeNull();
    expect(container.querySelector('a[href^="javascript:"]')).toBeNull();
  });
  it("typesets math after sanitizing, so KaTeX markup survives", () => {
    // The sanitize schema allows neither <math> nor style attributes; both
    // being present proves KaTeX ran after rehype-sanitize.
    const { container } = render(
      <SanitizedMarkdown
        chatMessage={"<math><mi>raw</mi></math> then $$x^2$$"}
        isEmpty={false}
      />,
    );
    const katex = container.querySelector(".katex");
    expect(katex?.querySelector("math")).not.toBeNull();
    expect(katex?.querySelector("[style]")).not.toBeNull();
    expect(container.querySelectorAll("math")).toHaveLength(1);
  });
  it("does not show the sanitization warning for malformed TeX", () => {
    const { container } = render(
      <SanitizedMarkdown chatMessage={"$$\\frac{1}{$$"} isEmpty={false} />,
    );
    expect(container.querySelector(".katex-error")).not.toBeNull();
    expect(screen.queryByText(/security sanitization/)).toBeNull();
  });
});
