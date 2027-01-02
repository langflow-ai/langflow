/**
 * Auto-login starts a session from the cookies the server sets.
 *
 * The auto-login response body carries no tokens, so the hook must treat a
 * successful response as the signal and must never pass anything it finds in
 * the body on to the app.
 */

const mockLogin = jest.fn();
const mockSetUserData = jest.fn();
const mockGetUser = jest.fn();
const mockSetAutoLogin = jest.fn();

jest.mock("@/constants/constants", () => ({
  AUTO_LOGIN_MAX_RETRY_DELAY: 30000,
  AUTO_LOGIN_RETRY_DELAY: 1000,
  IS_AUTO_LOGIN: true,
}));

jest.mock("@/contexts/authContext", () => {
  const { createContext } = jest.requireActual("react");
  return {
    AuthContext: createContext({
      login: (...args: unknown[]) => mockLogin(...args),
      setUserData: (...args: unknown[]) => mockSetUserData(...args),
      getUser: (...args: unknown[]) => mockGetUser(...args),
    }),
  };
});

jest.mock("@/stores/authStore", () => {
  const getState = () => ({
    setAutoLogin: (...args: unknown[]) => mockSetAutoLogin(...args),
    isAuthenticated: false,
    autoLogin: undefined,
  });
  const store = (selector: (state: Record<string, unknown>) => unknown) =>
    selector(getState());
  store.getState = getState;
  return { __esModule: true, default: store };
});

jest.mock("@/controllers/API/api", () => ({
  api: {
    get: jest.fn(),
  },
}));

jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: jest.fn((endpoint: string) => `/api/v1/${endpoint.toLowerCase()}`),
}));

jest.mock("@/controllers/API/services/request-processor", () => ({
  UseRequestProcessor: () => ({
    query: (_key: string[], fn: () => Promise<null>) => ({ refetch: fn }),
  }),
}));

import { renderHook } from "@testing-library/react";
import { useGetAutoLogin } from "../use-get-autologin";

const mockApiGet = require("@/controllers/API/api").api.get;

const runAutoLogin = async () => {
  const { result } = renderHook(() => useGetAutoLogin({}));
  await (
    result.current as unknown as { refetch: () => Promise<null> }
  ).refetch();
};

describe("useGetAutoLogin - cookie session", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("should_start_the_session_when_the_response_body_has_no_tokens", async () => {
    mockApiGet.mockResolvedValue({
      data: { message: "Auto login successful", auto_login: true },
    });

    await runAutoLogin();

    expect(mockApiGet).toHaveBeenCalledWith("/api/v1/autologin");
    expect(mockLogin).toHaveBeenCalledTimes(1);
    expect(mockLogin).toHaveBeenCalledWith(null, "auto");
    expect(mockSetAutoLogin).toHaveBeenCalledWith(true);
  });

  it("should_not_pass_tokens_from_the_response_body_to_the_app", async () => {
    // A server that predates the cookie-only response still returns tokens.
    mockApiGet.mockResolvedValue({
      data: {
        access_token: "body-access-token",
        refresh_token: "body-refresh-token",
        token_type: "bearer",
      },
    });

    await runAutoLogin();

    expect(mockLogin).toHaveBeenCalledWith(null, "auto");
    expect(mockSetUserData).not.toHaveBeenCalled();
    expect(mockSetAutoLogin).toHaveBeenCalledWith(true);
  });

  it("should_not_start_a_session_when_auto_login_is_disabled", async () => {
    mockApiGet.mockRejectedValue({
      name: "AxiosError",
      response: {
        status: 403,
        data: {
          detail: { message: "Auto login is disabled.", auto_login: false },
        },
      },
    });

    await runAutoLogin();

    expect(mockLogin).not.toHaveBeenCalled();
    expect(mockSetAutoLogin).toHaveBeenCalledWith(false);
    expect(mockSetAutoLogin).not.toHaveBeenCalledWith(true);
  });
});
