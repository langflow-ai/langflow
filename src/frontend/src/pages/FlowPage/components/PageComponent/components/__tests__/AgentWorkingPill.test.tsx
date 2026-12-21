import { render, screen } from "@testing-library/react";
import { AgentWorkingPill } from "../AgentWorkingPill";

jest.mock("react-i18next", () => ({
  useTranslation: () => ({ t: (key: string) => key }),
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name }: { name: string }) => <span data-icon={name} />,
}));

describe("AgentWorkingPill", () => {
  it("says the agent is editing and shows its latest change", () => {
    render(<AgentWorkingPill summary="Added Web Search" />);

    const pill = screen.getByTestId("agent-working-pill");
    expect(pill).toHaveTextContent("agentActivity.working");
    expect(pill).toHaveTextContent("Added Web Search");
    expect(pill.querySelector('[data-icon="Lock"]')).not.toBeNull();
  });

  it("shows only the label before the first change arrives", () => {
    render(<AgentWorkingPill />);

    expect(screen.getByTestId("agent-working-pill")).toHaveTextContent(
      /^agentActivity\.working$/,
    );
  });

  // The canvas status region already announces each change; the pill must not repeat it.
  it("stays out of the accessibility tree", () => {
    render(<AgentWorkingPill summary="Added Web Search" />);

    expect(screen.getByTestId("agent-working-pill")).toHaveAttribute(
      "aria-hidden",
      "true",
    );
  });

  it("lets clicks reach the canvas underneath", () => {
    render(<AgentWorkingPill />);

    expect(screen.getByTestId("agent-working-pill")).toHaveClass(
      "pointer-events-none",
    );
  });
});
