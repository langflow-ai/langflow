/**
 * The HTTP calls of the synchronous multiplayer model.
 *
 * - `GET  /api/v2/flows/{id}`: the flow at a revision (join).
 * - `POST /api/v2/flows/{id}/ops`: one operation batch.
 * - `GET  /api/v2/flows/{id}/revisions?after=R`: the revisions after R (poll).
 * - `POST /api/v1/flows/`: a copy of the local flow (backup before sync).
 */

import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import type { Operation } from "./engine";

export type JoinAnswer = { revision: number; data: string };

export type OpsAnswer = {
  status: "applied" | "already_applied";
  /** The flow's latest revision after the write. */
  revision: number;
  start_revision: number;
  end_revision: number;
};

export type RevisionsAnswer = {
  latest_revision: number;
  retention_gap: boolean;
  revisions: { revision: number; operations: Operation[] }[];
};

export type OpsRequest = {
  request_id: string;
  base_revision: number;
  operations: Operation[];
};

/** A failed call: the HTTP status (0 when no answer came) and the server's detail. */
export class TransportError extends Error {
  readonly status: number;
  readonly detail: Record<string, unknown>;

  constructor(
    status: number,
    detail: Record<string, unknown>,
    message: string,
  ) {
    super(message);
    this.name = "TransportError";
    // Keep `instanceof` working when the class is compiled to ES5.
    Object.setPrototypeOf(this, new.target.prototype);
    this.status = status;
    this.detail = detail;
  }

  get code(): string | undefined {
    const code = this.detail.code;
    return typeof code === "string" ? code : undefined;
  }
}

export interface Transport {
  join(flowId: string): Promise<JoinAnswer>;
  postOps(flowId: string, body: OpsRequest): Promise<OpsAnswer>;
  revisionsAfter(flowId: string, after: number): Promise<RevisionsAnswer>;
  /** Save `data` as a new flow; returns the new flow's name. */
  createCopy(flowId: string, data: string): Promise<string>;
  /** The flow's version token, and the latest revision it belongs to. */
  flowToken(
    flowId: string,
  ): Promise<{ token: string | null; revision: number }>;
}

function transportError(error: unknown): TransportError {
  const response = (
    error as { response?: { status?: number; data?: { detail?: unknown } } }
  )?.response;
  const raw = response?.data?.detail;
  const detail =
    raw && typeof raw === "object"
      ? (raw as Record<string, unknown>)
      : raw !== undefined
        ? { message: String(raw) }
        : {};
  const message =
    typeof detail.message === "string"
      ? detail.message
      : ((error as Error)?.message ?? "Request failed");
  return new TransportError(response?.status ?? 0, detail, message);
}

async function call<T>(request: () => Promise<{ data: T }>): Promise<T> {
  try {
    return (await request()).data;
  } catch (error) {
    throw transportError(error);
  }
}

// Graphs stay JSON text: the engine reads text, and parsing a flow only to
// write it back out costs as much as the flow.
const asText = { transformResponse: (body: string) => body };

/** Copy names follow the doc: the flow's name with `_copy`. */
type CopySource = () => {
  name: string;
  description?: string;
  folder_id?: string | null;
};

export function httpTransport(copySource: CopySource): Transport {
  const v2 = (flowId: string, path = "") =>
    `${getURL("FLOWS", {}, true)}/${flowId}${path}`;
  return {
    async join(flowId) {
      const text = await call(() => api.get<string>(v2(flowId), asText));
      const revision = Number(/^\{"revision":(\d+),/.exec(text)?.[1]);
      if (!Number.isInteger(revision))
        throw new TransportError(0, {}, "Unexpected join answer");
      // The answer is `{"revision":N,"data":<graph>}`: cut the graph text out
      // instead of parsing it.
      const data = text.slice(text.indexOf('"data":') + 7, -1);
      return { revision, data };
    },
    postOps(flowId, body) {
      return call(() => api.post<OpsAnswer>(v2(flowId, "/ops"), body));
    },
    revisionsAfter(flowId, after) {
      return call(() =>
        api.get<RevisionsAnswer>(v2(flowId, "/revisions"), {
          params: { after },
        }),
      );
    },
    async flowToken(flowId) {
      const flow = await call(() =>
        api.get<{ version_token?: string | null; latest_revision?: number }>(
          `${getURL("FLOWS")}/${flowId}`,
        ),
      );
      return {
        token: flow.version_token ?? null,
        revision: flow.latest_revision ?? 0,
      };
    },
    async createCopy(_flowId, data) {
      const source = copySource();
      const created = await call(() =>
        api.post<{ name: string }>(`${getURL("FLOWS")}/`, {
          name: `${source.name}_copy`,
          description: source.description ?? "",
          folder_id: source.folder_id ?? null,
          data: JSON.parse(data),
        }),
      );
      return created.name;
    },
  };
}
