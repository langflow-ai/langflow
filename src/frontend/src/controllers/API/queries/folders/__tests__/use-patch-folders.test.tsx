import {
  QueryClient,
  QueryClientProvider,
  useQuery,
} from "@tanstack/react-query";
import { act, renderHook, waitFor } from "@testing-library/react";
import type { PropsWithChildren } from "react";
import { usePatchFolders } from "../use-patch-folders";

const mockPatch = jest.fn();

jest.mock("@/controllers/API/api", () => ({
  api: { patch: (...args: unknown[]) => mockPatch(...args) },
}));

it("reports a save once the open project's saved config is back", async () => {
  const client = new QueryClient({
    defaultOptions: { queries: { retry: false } },
  });
  let stored = { tool_packs: ["first"] };
  let holdRead = false;
  let answerRead: (() => void) | undefined;
  const readProject = () =>
    holdRead
      ? new Promise((resolve) => {
          answerRead = () => resolve({ project_config: stored });
        })
      : Promise.resolve({ project_config: stored });
  const { result } = renderHook(
    () => {
      useQuery({ queryKey: ["useGetFolder", "p1", {}], queryFn: readProject });
      return usePatchFolders();
    },
    {
      wrapper: ({ children }: PropsWithChildren) => (
        <QueryClientProvider client={client}>{children}</QueryClientProvider>
      ),
    },
  );
  await waitFor(() =>
    expect(client.getQueryData(["useGetFolder", "p1", {}])).toBeDefined(),
  );

  stored = { tool_packs: ["first", "second"] };
  holdRead = true;
  mockPatch.mockResolvedValue({ data: { flows_updated: 1 } });
  const configOnSuccess: unknown[] = [];
  act(() =>
    result.current.mutate(
      { folderId: "p1", data: { project_config: stored } },
      {
        onSuccess: () =>
          configOnSuccess.push(client.getQueryData(["useGetFolder", "p1", {}])),
      },
    ),
  );

  await waitFor(() => expect(answerRead).toBeDefined());
  expect(configOnSuccess).toEqual([]);
  expect(result.current.isPending).toBe(true);

  act(() => answerRead?.());
  await waitFor(() =>
    expect(configOnSuccess).toEqual([
      { project_config: { tool_packs: ["first", "second"] } },
    ]),
  );
});
