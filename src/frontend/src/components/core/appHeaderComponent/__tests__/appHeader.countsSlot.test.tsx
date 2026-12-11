import { render, screen } from "@testing-library/react";
import { TooltipProvider } from "@/components/ui/tooltip";
import AppHeader from "../index";

jest.mock("@/assets/LangflowLogo.svg?react", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/alerts/alertDropDown", () => ({
  __esModule: true,
  default: ({ children }: { children: React.ReactNode }) => <>{children}</>,
}));
jest.mock("@/components/common/modelProviderCountComponent", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/customization/components/custom-AccountMenu", () => ({
  __esModule: true,
  default: () => null,
}));
jest.mock("@/customization/components/custom-langflow-counts", () => ({
  __esModule: true,
  default: () => <span data-testid="counts-slot" />,
}));
jest.mock("@/customization/components/custom-org-selector", () => ({
  __esModule: true,
  CustomOrgSelector: () => null,
}));
jest.mock("@/customization/hooks/use-custom-navigate", () => ({
  useCustomNavigate: () => jest.fn(),
}));
jest.mock("../components/FlowMenu", () => ({
  __esModule: true,
  default: () => null,
}));

const hiddenBelowLg = (element: Element): boolean => {
  for (let node: Element | null = element; node; node = node.parentElement) {
    if (node.classList.contains("hidden")) return true;
  }
  return false;
};

describe("AppHeader counts slot", () => {
  // A distribution can show its own items there on a narrow window, such as
  // an update indicator; the slot decides what to hide.
  it("should_not_hide_the_counts_slot_when_the_window_is_narrower_than_lg", () => {
    render(
      <TooltipProvider>
        <AppHeader />
      </TooltipProvider>,
    );

    expect(hiddenBelowLg(screen.getByTestId("counts-slot"))).toBe(false);
  });
});
