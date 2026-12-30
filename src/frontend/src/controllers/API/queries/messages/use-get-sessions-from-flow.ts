import { type InfiniteData, keepPreviousData } from "@tanstack/react-query";
import { isAuthenticatedPlayground } from "@/modals/IOModal/helpers/playground-auth";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type {
  SessionInfo,
  SessionSource,
} from "@/types/zustand/sessionManager";
import { api } from "../../api";
import { getURL } from "../../helpers/constants";
import {
  isRetryableServerError,
  UseRequestProcessor,
} from "../../services/request-processor";

const SESSIONS_PAGE_SIZE = 100;

interface SessionsPage {
  sessions: SessionInfo[];
  nextOffset?: number;
}

interface SessionResponse {
  id: string;
  source?: SessionSource | null;
}

type SessionResponseItem = SessionResponse | string;

// Moves the default session (the flow id) to the front, adding it if absent.
function pinDefaultSession(
  sessions: SessionInfo[],
  id?: string,
): SessionInfo[] {
  if (!id) return sessions;
  return [
    { id, isLocal: false },
    ...sessions.filter((session) => session.id !== id),
  ];
}

async function getSessionsPage(
  id: string | undefined,
  offset: number,
): Promise<SessionsPage> {
  const isPlaygroundPage = useFlowStore.getState().playgroundPage;

  // Anonymous/auto-login playground: sessionStorage holds the complete local
  // history, so it is a single page.
  if (isPlaygroundPage && !isAuthenticatedPlayground()) {
    const stored: { session_id?: string | null }[] = JSON.parse(
      window.sessionStorage.getItem(id ?? "") || "[]",
    );
    const sessionIds = new Set(
      stored.flatMap(({ session_id }) => (session_id ? [session_id] : [])),
    );
    return {
      sessions: pinDefaultSession(
        [...sessionIds].map((sessionId) => ({ id: sessionId, isLocal: false })),
        id,
      ),
    };
  }

  // One lookahead row detects the last page without a count or an empty-page click.
  const page = { limit: SESSIONS_PAGE_SIZE + 1, offset };
  const { data } = isPlaygroundPage
    ? await api.get<SessionResponseItem[]>(
        `${getURL("MESSAGES")}/shared/sessions`,
        {
          params: {
            ...page,
            source_flow_id: useFlowsManagerStore.getState().currentFlowId,
            include_source: true,
          },
        },
      )
    : await api.get<SessionResponseItem[]>(`${getURL("MESSAGES")}/sessions`, {
        params: {
          ...page,
          include_source: true,
          ...(id ? { flow_id: id } : {}),
        },
      });
  const sessions = data.slice(0, SESSIONS_PAGE_SIZE).map((item) => {
    const { id: sessionId, source } =
      typeof item === "string" ? { id: item, source: undefined } : item;
    return {
      id: sessionId,
      isLocal: false,
      ...(source ? { source } : {}),
    };
  });

  return {
    // The shared playground lists the virtual default session first.
    sessions:
      isPlaygroundPage && offset === 0
        ? pinDefaultSession(sessions, id)
        : sessions,
    nextOffset:
      data.length > SESSIONS_PAGE_SIZE
        ? offset + SESSIONS_PAGE_SIZE
        : undefined,
  };
}

// A session created while paging shifts later pages by one, so the same id
// can arrive twice; keep its first (most recent) position.
const flattenSessions = (data: InfiniteData<SessionsPage>): SessionInfo[] => {
  const sessions = new Map<string, SessionInfo>();
  for (const session of data.pages.flatMap((page) => page.sessions)) {
    if (!sessions.has(session.id)) sessions.set(session.id, session);
  }
  return [...sessions.values()];
};

/**
 * Sessions of a flow, most recent activity first, one page of
 * `SESSIONS_PAGE_SIZE` at a time (`fetchNextPage` loads older ones). `data` is
 * the de-duplicated list of every loaded page.
 */
export function useGetSessionsFromFlowQuery({
  id,
  enabled = true,
}: {
  id?: string;
  enabled?: boolean;
}) {
  const { infiniteQuery } = UseRequestProcessor();

  return infiniteQuery<SessionsPage, SessionInfo[]>({
    queryKey: ["useGetSessionsFromFlowQuery", { id }],
    queryFn: ({ pageParam }) => getSessionsPage(id, pageParam),
    initialPageParam: 0,
    getNextPageParam: (page) => page.nextOffset,
    select: flattenSessions,
    placeholderData: keepPreviousData,
    enabled,
    // "Show more" is waited on by the user: one quick retry covers a transient
    // failure, then the error is shown instead of a spinner through the
    // default five retries (~30 s of backoff).
    retry: (failureCount, error) =>
      failureCount < 1 && isRetryableServerError(error),
    // Invalidation refetches every loaded page, so a focus refetch would cost
    // one request per page. Sends, renames and deletes in this tab already
    // invalidate the list; changes from other tabs show up on the next one.
    refetchOnWindowFocus: false,
  });
}
