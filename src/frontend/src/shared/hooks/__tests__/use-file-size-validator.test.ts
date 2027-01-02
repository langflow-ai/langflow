import { renderHook } from "@testing-library/react";
import useFileSizeValidator from "@/shared/hooks/use-file-size-validator";
import { useUtilityStore } from "@/stores/utilityStore";

const MB = 1024 * 1024;

function fileOf(sizeMb: number): File {
  const file = new File(["x"], "notes.txt", { type: "text/plain" });
  Object.defineProperty(file, "size", { value: sizeMb * MB });
  return file;
}

describe("useFileSizeValidator", () => {
  beforeEach(() => {
    useUtilityStore.setState({
      maxFileSizeUpload: 100 * MB,
      publicMaxFileSizeUpload: 10 * MB,
    });
  });

  it("refuses a file over the public limit before a visitor uploads it", () => {
    const { result } = renderHook(() => useFileSizeValidator(true));

    expect(() => result.current.validateFileSize(fileOf(20))).toThrow();
    expect(result.current.validateFileSize(fileOf(5))).toBe(true);
  });

  it("keeps the general limit for the owner's uploads", () => {
    const { result } = renderHook(() => useFileSizeValidator());

    expect(result.current.validateFileSize(fileOf(20))).toBe(true);
    expect(() => result.current.validateFileSize(fileOf(200))).toThrow();
  });
});
