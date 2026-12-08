import { render } from "@testing-library/react";
import { createRef } from "react";
import { SitelasIcon } from "../index";

describe("SitelasIcon", () => {
  it("forwards the ref and props to the svg", () => {
    const ref = createRef<SVGSVGElement>();
    const { container } = render(
      <SitelasIcon ref={ref} className="h-4 w-4" aria-label="Sitelas" />,
    );

    const svg = container.querySelector("svg");
    expect(svg).toHaveClass("h-4", "w-4");
    expect(svg).toHaveAttribute("aria-label", "Sitelas");
    expect(ref.current).toBe(svg);
  });

  it("inverts the tile on dark backgrounds", () => {
    const { container: light } = render(<SitelasIcon />);
    const { container: dark } = render(<SitelasIcon isDark />);

    expect(light.querySelector("rect")).toHaveAttribute("fill", "#000000");
    expect(dark.querySelector("rect")).toHaveAttribute("fill", "#FFFFFF");
    expect(dark.querySelector("svg")).not.toHaveAttribute("isDark");
  });
});
