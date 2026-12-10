import { render, screen } from "@testing-library/react";
import { PAGE_CONTAINER } from "@/components/core/shellHeader";
import CustomSettingsPageFrame from "./custom-settings-page-frame";

const renderFrame = () =>
  render(
    <CustomSettingsPageFrame
      title="Settings"
      description="Preferences"
      items={[{ title: "General", href: "/settings/general", icon: null }]}
    >
      <div>Settings content</div>
    </CustomSettingsPageFrame>,
  );

describe("CustomSettingsPageFrame", () => {
  it("renders only the content: the settings menu lives in the app sidebar", () => {
    renderFrame();

    expect(screen.getByText("Settings content")).toBeInTheDocument();
    // No duplicate menu or visible page title inside the frame.
    expect(screen.queryByText("General")).not.toBeInTheDocument();
    expect(screen.queryByText("Preferences")).not.toBeInTheDocument();
  });

  it("scrolls the content in the same column as every other shell page", () => {
    renderFrame();

    const scroller = screen.getByTestId("settings-content-scroll");
    expect(scroller).toContainElement(screen.getByText("Settings content"));
    expect(scroller).toHaveClass(
      "min-h-0",
      "overflow-y-auto",
      "overflow-x-clip",
    );
    const column = screen.getByText("Settings content").parentElement;
    for (const className of PAGE_CONTAINER.split(" ")) {
      expect(column).toHaveClass(className);
    }
  });
});
