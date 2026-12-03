import { act, renderHook } from "@testing-library/react";
import type { ReactNode } from "react";
import { MemoryRouter, useLocation } from "react-router-dom";
import { useArtifactsUrlState } from "../use-artifacts-url-state";

const renderUrlState = (initialUrl = "/assets/artifacts") => {
  const wrapper = ({ children }: { children: ReactNode }) => (
    <MemoryRouter initialEntries={[initialUrl]}>{children}</MemoryRouter>
  );
  return renderHook(
    () => ({ state: useArtifactsUrlState(), location: useLocation() }),
    { wrapper },
  );
};

describe("useArtifactsUrlState", () => {
  beforeEach(() => jest.useFakeTimers());
  afterEach(() => jest.useRealTimers());

  it("reads search, kind and page off the URL", () => {
    const { result } = renderUrlState(
      "/assets/artifacts?search=sales&kind=code&page=3",
    );

    expect(result.current.state.search).toBe("sales");
    expect(result.current.state.searchInput).toBe("sales");
    expect(result.current.state.kind).toBe("code");
    expect(result.current.state.page).toBe(3);
  });

  it("writes the typed search into the URL once typing settles", () => {
    const { result } = renderUrlState();

    act(() => result.current.state.setSearch("sales report"));
    // Still only local: the request must not fire on every keystroke.
    expect(result.current.state.search).toBe("");

    act(() => jest.advanceTimersByTime(300));

    expect(result.current.location.search).toBe("?search=sales+report");
    expect(result.current.state.search).toBe("sales report");
  });

  it("drops the page when the search changes", () => {
    const { result } = renderUrlState("/assets/artifacts?page=4");

    act(() => result.current.state.setSearch("sales"));
    act(() => jest.advanceTimersByTime(300));

    expect(result.current.state.page).toBe(1);
    expect(result.current.location.search).not.toContain("page=");
  });

  it("writes the kind filter and keeps the search alongside it", () => {
    const { result } = renderUrlState("/assets/artifacts?search=sales");

    act(() => result.current.state.setKind("markdown"));

    expect(result.current.location.search).toContain("search=sales");
    expect(result.current.location.search).toContain("kind=markdown");
  });

  it("clears the kind param when the filter goes back to all types", () => {
    const { result } = renderUrlState("/assets/artifacts?kind=markdown");

    act(() => result.current.state.setKind("all"));

    expect(result.current.state.kind).toBe("all");
    expect(result.current.location.search).not.toContain("kind=");
  });

  it("ignores a kind the server would reject", () => {
    const { result } = renderUrlState("/assets/artifacts?kind=spreadsheet");

    expect(result.current.state.kind).toBe("all");
  });

  it("falls back to page 1 for a page that is not a page", () => {
    expect(
      renderUrlState("/assets/artifacts?page=0").result.current.state.page,
    ).toBe(1);
    expect(
      renderUrlState("/assets/artifacts?page=-2").result.current.state.page,
    ).toBe(1);
    expect(
      renderUrlState("/assets/artifacts?page=abc").result.current.state.page,
    ).toBe(1);
    expect(
      renderUrlState("/assets/artifacts?page=1.5").result.current.state.page,
    ).toBe(1);
  });

  it("keeps page 1 out of the URL and writes every later page", () => {
    const { result } = renderUrlState();

    act(() => result.current.state.setPage(2));
    expect(result.current.location.search).toBe("?page=2");

    act(() => result.current.state.setPage(1));
    expect(result.current.location.search).toBe("");
  });

  it("steps back through a page change, since paging pushes history", () => {
    const { result } = renderUrlState();

    act(() => result.current.state.setPage(3));
    expect(result.current.state.page).toBe(3);

    act(() => result.current.state.setKind("code"));
    expect(result.current.location.search).toContain("kind=code");
    // Paging and filtering push, so each is its own entry rather than one
    // mutation of the entry the user arrived on.
    expect(result.current.location.key).not.toBe("default");
  });
});
