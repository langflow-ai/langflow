import { act, renderHook } from "@testing-library/react";
import { AxiosError, type AxiosResponse } from "axios";
import { useAttachTool } from "../hooks/use-attach-tool";
import type { CatalogOption } from "../tool-catalog.types";
import { action, toolComponent } from "./fixtures";

const mockMutateAsync = jest.fn();
const mockHookArgs = jest.fn();
jest.mock("@/controllers/API/queries/nodes/use-post-template-value", () => ({
  usePostTemplateValue: (args: unknown) => {
    mockHookArgs(args);
    return { mutateAsync: mockMutateAsync };
  },
}));

const httpError = (status: number, detail: string) =>
  httpFailure(status, { detail });

const httpFailure = (status: number, data: unknown) =>
  new AxiosError(
    `Request failed with status code ${status}`,
    "ERR",
    undefined,
    {},
    {
      status,
      data,
      // Retry immediately instead of backing off for a second.
      headers: { "retry-after": "0" },
    } as unknown as AxiosResponse,
  );

const option: CatalogOption = {
  componentType: "URLComponent",
  category: "data_source",
  component: toolComponent("URL"),
  isWired: false,
};

const setup = () => {
  const onAttached = jest.fn();
  const hook = renderHook(() =>
    useAttachTool({
      agentNodeId: "agent-1",
      agentNode: toolComponent("Agent"),
      onAttached,
    }),
  );
  return { hook, onAttached };
};

describe("useAttachTool", () => {
  beforeEach(() => {
    mockMutateAsync.mockReset();
    mockHookArgs.mockReset();
  });

  it("should_add_an_enabled_row_with_the_loaded_actions_when_the_update_call_succeeds", async () => {
    const actions = [action("fetch_content"), action("fetch_text", false)];
    mockMutateAsync.mockResolvedValue({
      template: { tools_metadata: { value: actions } },
    });
    const { hook, onAttached } = setup();

    let attached = false;
    await act(async () => {
      attached = await hook.result.current.attach(option);
    });

    expect(attached).toBe(true);
    expect(mockMutateAsync).toHaveBeenCalledWith({
      value: true,
      template: option.component.template,
      tool_mode: true,
    });
    // Never the Agent's own id: that id's outdated-code check would drop the call.
    expect(mockHookArgs).toHaveBeenCalledWith(
      expect.objectContaining({
        nodeId: "agent-1::tool_catalog",
        parameterId: "tool_mode",
      }),
    );
    expect(onAttached).toHaveBeenCalledWith(
      expect.objectContaining({
        component_type: "URLComponent",
        display_name: "URL",
        label: "URL",
        icon: "URL",
        category: "data_source",
        status: true,
        settings: {},
        actions,
        searchable: true,
      }),
    );
    expect(onAttached.mock.calls[0][0].id).toEqual(expect.any(String));
    expect(hook.result.current.error).toBeNull();
    expect(hook.result.current.pendingType).toBeNull();
  });

  it("should_show_the_refusal_and_add_nothing_on_4xx_without_retrying", async () => {
    mockMutateAsync.mockRejectedValue(httpError(403, "Integration blocked"));
    const { hook, onAttached } = setup();

    let attached = true;
    await act(async () => {
      attached = await hook.result.current.attach(option);
    });

    expect(attached).toBe(false);
    expect(mockMutateAsync).toHaveBeenCalledTimes(1);
    expect(onAttached).not.toHaveBeenCalled();
    expect(hook.result.current.error).toBe(
      "Couldn't load URL's actions: Integration blocked",
    );
  });

  it("should_retry_a_5xx_then_show_the_error_when_it_keeps_failing", async () => {
    mockMutateAsync.mockRejectedValue(httpError(500, "Build failed"));
    const { hook, onAttached } = setup();

    await act(async () => {
      await hook.result.current.attach(option);
    });

    expect(mockMutateAsync).toHaveBeenCalledTimes(3);
    expect(onAttached).not.toHaveBeenCalled();
    expect(hook.result.current.error).toBe(
      "Couldn't load URL's actions: Build failed",
    );
  });

  it.each([
    ["a 500 with no body", httpFailure(500, undefined)],
    ["an HTML error page", httpFailure(502, "<html>Bad gateway</html>")],
    ["an empty detail", httpError(500, "")],
    [
      "a dropped connection",
      new AxiosError("Network Error", "ERR_NETWORK", undefined, {}),
    ],
    ["a non-HTTP failure", new Error("Cannot read properties of undefined")],
  ])(
    "should_show_a_plain_retry_line_not_the_raw_error_for_%s",
    async (_, failure) => {
      mockMutateAsync.mockRejectedValue(failure);
      const { hook, onAttached } = setup();

      await act(async () => {
        await hook.result.current.attach(option);
      });

      expect(onAttached).not.toHaveBeenCalled();
      expect(hook.result.current.error).toBe(
        "Couldn't load URL's actions: the server couldn't complete the request. Try again.",
      );
    },
  );

  it("should_add_the_row_when_a_5xx_clears_on_retry", async () => {
    mockMutateAsync
      .mockRejectedValueOnce(httpError(502, "Bad gateway"))
      .mockResolvedValue({
        template: { tools_metadata: { value: [action("fetch_content")] } },
      });
    const { hook, onAttached } = setup();

    await act(async () => {
      await hook.result.current.attach(option);
    });

    expect(mockMutateAsync).toHaveBeenCalledTimes(2);
    expect(onAttached).toHaveBeenCalledTimes(1);
    expect(hook.result.current.error).toBeNull();
  });

  it("should_refuse_a_component_that_returns_no_actions", async () => {
    mockMutateAsync.mockResolvedValue(undefined);
    const { hook, onAttached } = setup();

    await act(async () => {
      await hook.result.current.attach(option);
    });

    expect(onAttached).not.toHaveBeenCalled();
    expect(hook.result.current.error).toBe(
      "Couldn't load URL's actions: the component returned no actions.",
    );
  });

  it("should_ignore_a_second_pick_while_one_is_loading_and_clear_the_error_on_request", async () => {
    let resolve: (value: unknown) => void = () => undefined;
    mockMutateAsync.mockReturnValue(
      new Promise((r) => {
        resolve = r;
      }),
    );
    const { hook, onAttached } = setup();

    let first: Promise<boolean> = Promise.resolve(false);
    let second = true;
    await act(async () => {
      first = hook.result.current.attach(option);
      second = await hook.result.current.attach(option);
    });
    expect(second).toBe(false);
    expect(hook.result.current.pendingType).toBe("URLComponent");

    await act(async () => {
      resolve({ template: {} });
      await first;
    });
    expect(mockMutateAsync).toHaveBeenCalledTimes(1);
    expect(onAttached).not.toHaveBeenCalled();
    expect(hook.result.current.error).not.toBeNull();

    act(() => hook.result.current.clearError());
    expect(hook.result.current.error).toBeNull();
  });
});
