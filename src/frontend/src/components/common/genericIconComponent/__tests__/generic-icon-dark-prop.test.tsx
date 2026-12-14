// Every icon render logged "React does not recognize the `isDark` prop on a
// DOM element": the generic icon passed `isDark` to the loaded icon, and icon
// components (lucide's included) spread the props they do not consume onto the
// <svg>. Dark-aware icons now read the dark store themselves, so no `isDark`
// prop is passed and nothing leaks onto the DOM.
jest.unmock("@/components/common/genericIconComponent");

// Reproduce the icon contract that leaks: lucide, and most icons under
// src/icons, forward every prop they do not consume onto the svg element.
const mockIconProps: Record<string, unknown>[] = [];
jest.mock("@/utils/styleUtils", () => {
  const { forwardRef } = jest.requireActual("react");
  return {
    getCachedIcon: () => null,
    getNodeIcon: () =>
      Promise.resolve(
        forwardRef((props: Record<string, unknown>, ref: unknown) => {
          mockIconProps.push(props);
          return <svg ref={ref as React.Ref<SVGSVGElement>} {...props} />;
        }),
      ),
  };
});

let mockDark = false;
jest.mock("@/stores/darkStore", () => ({
  __esModule: true,
  useDarkStore: (selector?: (state: { dark: boolean }) => unknown) =>
    selector ? selector({ dark: mockDark }) : { dark: mockDark },
}));

import { render, screen } from "@testing-library/react";
import { AnthropicIcon } from "@/icons/Anthropic";
import { AWSIcon } from "@/icons/AWS";
import { ConfluentIcon } from "@/icons/Confluent";
import { ValkeyIcon } from "@/icons/Valkey";

const ForwardedIconComponent = jest.requireActual(
  "@/components/common/genericIconComponent",
).default;

const UNKNOWN_PROP_MESSAGE = "does not recognize the";

describe("ForwardedIconComponent dark handling", () => {
  let consoleErrorSpy: jest.SpyInstance;

  beforeEach(() => {
    mockDark = false;
    consoleErrorSpy = jest.spyOn(console, "error").mockImplementation(() => {});
  });

  afterEach(() => {
    consoleErrorSpy.mockRestore();
  });

  const unknownPropCalls = () =>
    consoleErrorSpy.mock.calls.filter((call) =>
      call.some(
        (arg) => typeof arg === "string" && arg.includes(UNKNOWN_PROP_MESSAGE),
      ),
    );

  it("should_not_warn_about_an_unknown_prop_in_light_mode", async () => {
    render(<ForwardedIconComponent name="Check" />);
    await screen.findByTestId("icon-Check");

    expect(unknownPropCalls()).toEqual([]);
  });

  it("should_not_warn_about_an_unknown_prop_in_dark_mode", async () => {
    mockDark = true;

    render(<ForwardedIconComponent name="Check" />);
    await screen.findByTestId("icon-Check");

    expect(unknownPropCalls()).toEqual([]);
  });

  // React logs the unknown-prop warning once per prop name per page, so this
  // asserts the cause directly: no dark flag is handed to the icon at all.
  it("should_not_pass_a_dark_flag_to_the_loaded_icon", async () => {
    mockDark = true;
    mockIconProps.length = 0;

    render(<ForwardedIconComponent name="Check" />);
    const icon = await screen.findByTestId("icon-Check");

    expect(mockIconProps.length).toBeGreaterThan(0);
    mockIconProps.forEach((props) => {
      expect(Object.keys(props)).not.toContain("isDark");
    });
    expect(icon.getAttribute("isdark")).toBeNull();
  });
});

// One icon per shape that used to take `isDark` as a prop: a two-variant
// branch (Anthropic), a single fill (AWS), a derived value in a block body
// (Confluent) and an icon whose wrapper used to read the store (Valkey).
describe("dark-aware icons", () => {
  const fillOf = (ui: React.ReactElement, selector: string) => {
    const { container } = render(ui);
    return container.querySelector(selector)?.getAttribute("fill");
  };

  beforeEach(() => {
    mockDark = false;
  });

  it("should_render_light_marks_when_the_store_is_light", () => {
    expect(fillOf(<AnthropicIcon />, "path")).toBe("#1F1F1E");
    expect(fillOf(<AWSIcon />, "path")).toBe("#252f3e");
    expect(fillOf(<ValkeyIcon />, "svg")).toBe("#0A0A0A");
  });

  it("should_render_dark_marks_when_the_store_is_dark", () => {
    mockDark = true;

    expect(fillOf(<AnthropicIcon />, "path")).toBe("#FAFAF8");
    expect(fillOf(<AWSIcon />, "path")).toBe("#ffffff");
    expect(fillOf(<ValkeyIcon />, "svg")).toBe("#ffffff");
  });

  it("should_use_the_dark_stroke_for_a_derived_value", () => {
    mockDark = true;
    const { container } = render(<ConfluentIcon />);

    expect(container.querySelector("[stroke]")?.getAttribute("stroke")).toBe(
      "#7DA6FF",
    );
  });

  it("should_not_leak_a_dark_flag_onto_a_dark_aware_svg", () => {
    mockDark = true;
    const { container } = render(<AnthropicIcon />);
    const svg = container.querySelector("svg") as SVGSVGElement;

    expect(svg.getAttribute("isdark")).toBeNull();
    expect(svg.getAttribute("isDark")).toBeNull();
  });
});
