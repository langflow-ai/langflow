import { render, screen } from "@testing-library/react";
import CustomLangflowCounts from "../custom-langflow-counts";

jest.mock(
  "@/components/core/appHeaderComponent/components/langflow-counts",
  () => ({
    LangflowCounts: () => <span data-testid="community-counts" />,
  }),
);

describe("CustomLangflowCounts", () => {
  it("should_hide_the_community_counts_when_the_window_is_narrower_than_lg", () => {
    render(<CustomLangflowCounts />);

    const slot = screen.getByTestId("community-counts").parentElement;
    expect(slot).toHaveClass("hidden", "lg:inline-flex");
  });
});
