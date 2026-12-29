const mockIBMBobIcon = jest.fn();
const mockVllmIcon = jest.fn();
const mockOpenRAGIcon = jest.fn();
const mockFigraniumIcon = jest.fn();
const mockKeenableIcon = jest.fn();
const mockOlostepIcon = jest.fn();
const mockAutomatioIcon = jest.fn();

jest.mock("@/icons/IBM", () => ({
  IBMBobIcon: mockIBMBobIcon,
}));

jest.mock("@/icons/vLLM", () => ({
  VllmIcon: mockVllmIcon,
}));

jest.mock("@/icons/OpenRAG", () => ({
  OpenRAGIcon: mockOpenRAGIcon,
}));

jest.mock("@/icons/Figranium", () => ({
  FigraniumIcon: mockFigraniumIcon,
}));

jest.mock("@/icons/Keenable", () => ({
  KeenableIcon: mockKeenableIcon,
}));

jest.mock("@/icons/Olostep", () => ({
  OlostepIcon: mockOlostepIcon,
}));

jest.mock("@/icons/Automatio", () => ({
  AutomatioIcon: mockAutomatioIcon,
}));

import { lazyIconsMapping } from "../lazyIconImports";

describe("lazyIconsMapping", () => {
  it("loads the IBM Bob pictogram", async () => {
    const { default: icon } = await lazyIconsMapping.IBMBob();

    expect(icon).toBe(mockIBMBobIcon);
  });

  it("loads the vLLM provider icon", async () => {
    const { default: icon } = await lazyIconsMapping.vLLM();

    expect(icon).toBe(mockVllmIcon);
  });

  it("loads the OpenRAG icon", async () => {
    const { default: icon } = await lazyIconsMapping.OpenRAG();

    expect(icon).toBe(mockOpenRAGIcon);
  });

  it("loads the Figranium bundle icon", async () => {
    const { default: icon } = await lazyIconsMapping.Figranium();

    expect(icon).toBe(mockFigraniumIcon);
  });

  it("loads the Keenable bundle icon", async () => {
    const { default: icon } = await lazyIconsMapping.Keenable();

    expect(icon).toBe(mockKeenableIcon);
  });

  it("loads the Automatio bundle icon", async () => {
    const { default: icon } = await lazyIconsMapping.Automatio();

    expect(icon).toBe(mockAutomatioIcon);
  });

  it("loads the Olostep bundle icon", async () => {
    const { default: icon } = await lazyIconsMapping.Olostep();

    expect(icon).toBe(mockOlostepIcon);
  });
});
