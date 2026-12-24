import { render } from "@testing-library/react";

let mockLocation = { pathname: "/", search: "" };
const mockNavigateTo = jest.fn();

jest.mock("react-router-dom", () => ({
  ...jest.requireActual("react-router-dom"),
  useLocation: () => mockLocation,
}));

jest.mock("@/constants/constants", () => ({
  IS_AUTO_LOGIN: false,
  LANGFLOW_ACCESS_TOKEN_EXPIRE_SECONDS: 3240,
  LANGFLOW_ACCESS_TOKEN_EXPIRE_SECONDS_ENV: Number.NaN,
}));

jest.mock("@/controllers/API/queries/auth", () => ({
  useRefreshAccessToken: () => ({ mutate: jest.fn() }),
}));

jest.mock("@/customization/components/custom-navigate", () => ({
  CustomNavigate: ({ to }: { to: string }) => {
    mockNavigateTo(to);
    return null;
  },
}));

jest.mock("@/stores/authStore", () => ({
  __esModule: true,
  default: (
    selector: (state: {
      isAuthenticated: boolean;
      autoLogin: boolean;
    }) => unknown,
  ) => selector({ isAuthenticated: false, autoLogin: false }),
}));

import { ProtectedRoute } from "../index";

function redirectFor(pathname: string, search = ""): string {
  mockLocation = { pathname, search };
  mockNavigateTo.mockClear();
  render(
    <ProtectedRoute>
      <div>child</div>
    </ProtectedRoute>,
  );
  return mockNavigateTo.mock.calls[0][0];
}

describe("ProtectedRoute - login redirect", () => {
  beforeEach(() => sessionStorage.clear());

  it("keeps the query string of the page that asked for sign-in", () => {
    const search = `?url=${encodeURIComponent("https://docs.langflow.org/files/flow.json")}`;

    const target = redirectFor("/import", search);

    const redirect = new URLSearchParams(target.split("?")[1]).get("redirect");
    expect(redirect).toBe(`/import${search}`);
  });

  it("keeps a path that has no query string unchanged", () => {
    expect(redirectFor("/settings/general")).toBe(
      `/login?redirect=${encodeURIComponent("/settings/general")}`,
    );
  });

  it.each(["/", "/flows"])("adds no redirect for the home path %s", (path) => {
    expect(redirectFor(path)).toBe("/login");
  });
});
