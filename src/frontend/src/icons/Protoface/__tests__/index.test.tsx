import { render } from "@testing-library/react";
import { createRef } from "react";
import { lazyIconsMapping } from "../../lazyIconImports";

let mockDark = false;

jest.mock("@/stores/darkStore", () => ({
  useDarkStore: (selector: (state: { dark: boolean }) => unknown) =>
    selector({ dark: mockDark }),
}));

describe("Protoface bundle icon", () => {
  it.each([false, true])(
    "loads through the icon picker in dark mode %s",
    async (dark) => {
      mockDark = dark;
      const { default: Icon } = await lazyIconsMapping.Protoface();
      const ref = createRef<SVGSVGElement>();
      const { container } = render(
        <Icon ref={ref} width={24} aria-label="Protoface" />,
      );
      expect(ref.current).toBe(container.querySelector("svg"));
      expect(ref.current).toHaveAttribute("width", "24");
      expect(ref.current).toHaveAttribute("aria-label", "Protoface");
      const image = container.querySelector("image");
      expect(image?.getAttribute("href")).toMatch(/^data:image\/png;base64,/);
      expect(image?.style.filter).toBe(dark ? "invert(1)" : "");
    },
  );

  it.each([
    [true, false],
    [false, true],
    [true, true],
    [false, false],
  ])("uses explicit isDark %s over store %s", async (isDark, storeDark) => {
    mockDark = storeDark;
    const { default: Icon } = await lazyIconsMapping.Protoface();
    const { container } = render(
      <Icon isDark={isDark} aria-label="Protoface" />,
    );
    const svg = container.querySelector("svg");
    expect(svg).not.toHaveAttribute("isDark");
    expect(svg).not.toHaveAttribute("isdark");
    expect(container.querySelector("image")?.style.filter).toBe(
      isDark ? "invert(1)" : "",
    );
  });
});
