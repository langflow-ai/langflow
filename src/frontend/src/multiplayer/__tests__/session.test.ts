// Two editor sessions on one flow, against an in-memory server that applies
// batches with the same engine the real server runs. Each case is a scenario
// of the Concurrency Model doc.

import { readFileSync } from "node:fs";
import { join } from "node:path";
import { applyBatch, loadEngine, type Operation } from "../engine";
import { MultiplayerSession, type View } from "../session";
import {
  type JoinAnswer,
  type OpsAnswer,
  type OpsRequest,
  type RevisionsAnswer,
  type Transport,
  TransportError,
} from "../transport";

const STARTER = join(
  __dirname,
  "../../../../backend/base/langflow/initial_setup/starter_projects/Basic Prompting.json",
);

type Graph = { nodes: Node[]; edges: Edge[] };
type Node = {
  id: string;
  data: { node: { template: Record<string, { value: unknown }> } };
};
type Edge = { id: string; source: string; target: string };

const CHAT_INPUT = "ChatInput-b6UCc";
const CHAT_OUTPUT = "ChatOutput-yK0AU";
const PROMPT = "Prompt-t2oaK";
const MODEL = "LanguageModelComponent-FLeYF";

function starterGraph(): string {
  const flow = JSON.parse(readFileSync(STARTER, "utf8"));
  return JSON.stringify({ nodes: flow.data.nodes, edges: flow.data.edges });
}

/** The server: one graph, one revision per operation, `request_id` retries. */
class FakeServer {
  graph: string;
  log: { revision: number; operations: Operation[] }[] = [];
  /** Revisions at or before this were removed by compaction. */
  compactedThrough = 0;
  requests = new Map<string, { body: string; start: number; end: number }>();
  /** Apply the next batch, then answer as if the connection dropped. */
  dropNextAnswer = false;
  posts = 0;
  /** Runs before the token read answers: another session writing meanwhile. */
  beforeTokenRead: (() => Promise<void>) | null = null;

  constructor(graph: string) {
    this.graph = graph;
  }

  get head(): number {
    return this.log.length;
  }

  transport(copies: string[] = []): Transport {
    return {
      join: async (): Promise<JoinAnswer> => ({
        revision: this.head,
        data: this.graph,
      }),
      postOps: async (_flowId, body) => this.post(body),
      revisionsAfter: async (_flowId, after): Promise<RevisionsAnswer> => {
        if (after < this.compactedThrough)
          return {
            latest_revision: this.head,
            retention_gap: true,
            revisions: [],
          };
        return {
          latest_revision: this.head,
          retention_gap: false,
          revisions: this.log.slice(after),
        };
      },
      flowToken: async () => {
        await this.beforeTokenRead?.();
        return { token: `token-${this.head}`, revision: this.head };
      },
      createCopy: async (_flowId, data) => {
        copies.push(data);
        return `Flow_copy_${copies.length}`;
      },
    };
  }

  private post(body: OpsRequest): OpsAnswer {
    this.posts += 1;
    const text = JSON.stringify(body.operations);
    const stored = this.requests.get(body.request_id);
    if (stored) {
      if (stored.body !== text)
        throw new TransportError(409, { code: "REQUEST_ID_REUSED" }, "reused");
      return {
        status: "already_applied",
        revision: this.head,
        start_revision: stored.start,
        end_revision: stored.end,
      };
    }
    let applied: string;
    try {
      applied = applyBatch(this.graph, body.operations).graph;
    } catch (error) {
      throw new TransportError(
        422,
        {
          code: (error as { code: string }).code,
          message: (error as Error).message,
          violations: [],
          latest_revision: this.head,
        },
        (error as Error).message,
      );
    }
    this.graph = applied;
    const start = this.head + 1;
    for (const operation of body.operations)
      this.log.push({ revision: this.head + 1, operations: [operation] });
    this.requests.set(body.request_id, { body: text, start, end: this.head });
    const answer: OpsAnswer = {
      status: "applied",
      revision: this.head,
      start_revision: start,
      end_revision: this.head,
    };
    if (this.dropNextAnswer) {
      this.dropNextAnswer = false;
      throw new TransportError(0, {}, "network error");
    }
    return answer;
  }
}

class FakeCanvas implements View {
  graph: string;
  isPaused = false;

  constructor(graph: string) {
    this.graph = graph;
  }

  read() {
    return this.graph;
  }

  show(graph: string) {
    this.graph = graph;
  }

  paused() {
    return this.isPaused;
  }

  parsed(): Graph {
    return JSON.parse(this.graph);
  }

  /** The user edits the canvas. */
  edit(change: (graph: Graph) => void) {
    const graph = this.parsed();
    change(graph);
    this.graph = JSON.stringify(graph);
  }

  field(nodeId: string, field: string): unknown {
    return this.parsed().nodes.find((node) => node.id === nodeId)?.data.node
      .template[field]?.value;
  }

  hasNode(nodeId: string): boolean {
    return this.parsed().nodes.some((node) => node.id === nodeId);
  }

  edgeBetween(source: string, target: string): Edge | undefined {
    return this.parsed().edges.find(
      (edge) => edge.source === source && edge.target === target,
    );
  }
}

function setField(nodeId: string, field: string, value: unknown) {
  return (graph: Graph) => {
    const node = graph.nodes.find((candidate) => candidate.id === nodeId);
    if (!node) throw new Error(`no node ${nodeId}`);
    node.data.node.template[field].value = value;
  };
}

function deleteNode(nodeId: string) {
  return (graph: Graph) => {
    graph.nodes = graph.nodes.filter((node) => node.id !== nodeId);
    graph.edges = graph.edges.filter(
      (edge) => edge.source !== nodeId && edge.target !== nodeId,
    );
  };
}

let requestCounter = 0;
const requestId = () =>
  `00000000-0000-4000-8000-${String(++requestCounter).padStart(12, "0")}`;

type Client = { session: MultiplayerSession; canvas: FakeCanvas };

const sessions: MultiplayerSession[] = [];

async function client(
  server: FakeServer,
  copies: string[] = [],
): Promise<Client> {
  const canvas = new FakeCanvas(server.graph);
  const session = new MultiplayerSession({
    flowId: "flow",
    transport: server.transport(copies),
    view: canvas,
    loadedRevision: server.head,
    pollMs: 1e9,
    hiddenPollMs: 1e9,
    retryMs: 1,
    newRequestId: requestId,
  });
  sessions.push(session);
  expect(await session.start()).toBe(true);
  return { session, canvas };
}

/** Capture the canvas and wait for the server's answer. */
async function save(c: Client) {
  c.session.capture();
  await c.session.whenSettled();
}

beforeAll(() => loadEngine());

afterEach(() => {
  for (const session of sessions.splice(0)) session.stop();
});

describe("MultiplayerSession", () => {
  it("stays off when the server has no multiplayer (501)", async () => {
    const server = new FakeServer(starterGraph());
    const transport = server.transport();
    transport.join = async () => {
      throw new TransportError(
        501,
        { code: "MULTIPLAYER_UNAVAILABLE" },
        "unavailable",
      );
    };
    const canvas = new FakeCanvas(server.graph);
    const session = new MultiplayerSession({
      flowId: "flow",
      transport,
      view: canvas,
      pollMs: 1e9,
    });
    sessions.push(session);
    expect(await session.start()).toBe(false);
    expect(session.active).toBe(false);
    canvas.edit(setField(CHAT_INPUT, "sender_name", "ignored"));
    session.capture();
    expect(server.posts).toBe(0);
  });

  it("keeps both edits when two users write different fields", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);

    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "Alice"));
    bob.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "Bob"));
    await save(alice);
    await save(bob);
    await alice.session.pollNow();

    for (const { canvas } of [alice, bob]) {
      expect(canvas.field(CHAT_INPUT, "sender_name")).toBe("Alice");
      expect(canvas.field(CHAT_OUTPUT, "sender_name")).toBe("Bob");
    }
    expect(alice.session.snapshot().revision).toBe(server.head);
    expect(bob.session.snapshot().revision).toBe(server.head);
  });

  it("lets the last write to the same field win", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);

    alice.canvas.edit(setField(PROMPT, "template", "from Alice"));
    await save(alice);
    bob.canvas.edit(setField(PROMPT, "template", "from Bob"));
    await save(bob);
    await alice.session.pollNow();

    expect(alice.canvas.field(PROMPT, "template")).toBe("from Bob");
    expect(server.head).toBe(2);
  });

  it("puts a pending edit to a node another user deleted in the failed-edits queue", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);

    bob.canvas.edit(deleteNode(CHAT_OUTPUT));
    await save(bob);

    // Alice has not seen the delete yet: her batch is refused (422), she
    // catches up, and the edit that no longer applies goes into the queue.
    alice.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "Alice"));
    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "Alice"));
    await save(alice);

    const failed = alice.session.snapshot().failed;
    expect(failed).toHaveLength(1);
    expect(failed[0].code).toBe("FLOW_OPERATION_INVALID");
    expect(alice.canvas.hasNode(CHAT_OUTPUT)).toBe(false);
    // One edit: both fields were one capture, so it fails as a whole.
    expect(alice.canvas.field(CHAT_INPUT, "sender_name")).not.toBe("Alice");
  });

  it("sends the edits that still apply after a rejection", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);

    bob.canvas.edit(deleteNode(CHAT_OUTPUT));
    await save(bob);

    // Two captures: two edits in one batch.
    alice.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "Alice"));
    alice.session.capture();
    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "Alice"));
    await save(alice);

    expect(alice.session.snapshot().failed).toHaveLength(1);
    expect(alice.canvas.field(CHAT_INPUT, "sender_name")).toBe("Alice");
    await bob.session.pollNow();
    expect(bob.canvas.field(CHAT_INPUT, "sender_name")).toBe("Alice");
    expect(alice.session.settled).toBe(true);
  });

  it("rebases pending edits on a poll and drops the ones that fail", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);

    bob.canvas.edit(deleteNode(CHAT_OUTPUT));
    await save(bob);

    // Alice's edit is captured but not sent yet: the poll runs first.
    alice.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "Alice"));
    alice.session.markDirty();
    await alice.session.pollNow();
    await alice.session.whenSettled();

    expect(alice.session.snapshot().failed).toHaveLength(1);
    expect(alice.canvas.hasNode(CHAT_OUTPUT)).toBe(false);
    expect(server.head).toBe(bob.session.snapshot().revision);
  });

  it("undoes only this user's edit", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);
    const before = alice.canvas.field(CHAT_INPUT, "sender_name");

    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "GPT-5.5"));
    await save(alice);
    bob.canvas.edit(setField(PROMPT, "template", "Be funny"));
    await save(bob);
    await alice.session.pollNow();

    alice.session.undo();
    await alice.session.whenSettled();
    await bob.session.pollNow();

    for (const { canvas } of [alice, bob]) {
      expect(canvas.field(CHAT_INPUT, "sender_name")).toBe(before);
      expect(canvas.field(PROMPT, "template")).toBe("Be funny");
    }
  });

  it("undoes and redoes to what this user saw when another user wrote the same field", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);
    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "GPT-5.4"));
    await save(alice);
    await bob.session.pollNow();

    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "GPT-5.5"));
    await save(alice);
    await bob.session.pollNow();
    bob.canvas.edit(setField(CHAT_INPUT, "sender_name", "Fable 5"));
    await save(bob);
    await alice.session.pollNow();
    expect(alice.canvas.field(CHAT_INPUT, "sender_name")).toBe("Fable 5");

    alice.session.undo();
    await alice.session.whenSettled();
    expect(alice.canvas.field(CHAT_INPUT, "sender_name")).toBe("GPT-5.4");

    alice.session.redo();
    await alice.session.whenSettled();
    await bob.session.pollNow();
    expect(alice.canvas.field(CHAT_INPUT, "sender_name")).toBe("Fable 5");
    expect(bob.canvas.field(CHAT_INPUT, "sender_name")).toBe("Fable 5");
  });

  it("puts an undo that no longer applies in the failed-edits queue", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);

    alice.canvas.edit((graph) => {
      graph.edges = graph.edges.filter(
        (edge) => !(edge.source === CHAT_INPUT && edge.target === MODEL),
      );
    });
    await save(alice);
    await bob.session.pollNow();
    bob.canvas.edit(deleteNode(MODEL));
    await save(bob);
    await alice.session.pollNow();

    alice.session.undo();
    await alice.session.whenSettled();

    const failed = alice.session.snapshot().failed;
    expect(failed).toHaveLength(1);
    expect(failed[0].edit.kind).toBe("undo");
    expect(alice.canvas.edgeBetween(CHAT_INPUT, MODEL)).toBeUndefined();
  });

  it("sends one request at a time and joins the edits made while it waits", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);

    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "one"));
    alice.session.capture();
    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "two"));
    alice.session.capture();
    alice.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "three"));
    await save(alice);

    // The first capture went out alone; the next two waited and went together.
    expect(server.posts).toBe(2);
    expect(JSON.parse(server.graph).nodes.length).toBeGreaterThan(0);
    const bob = await client(server);
    expect(bob.canvas.field(CHAT_INPUT, "sender_name")).toBe("two");
    expect(bob.canvas.field(CHAT_OUTPUT, "sender_name")).toBe("three");
  });

  it("sends a batch with no answer again with the same request_id", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);

    server.dropNextAnswer = true;
    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "once"));
    await save(alice);

    expect(server.posts).toBe(2);
    expect(server.head).toBe(1);
    expect(alice.session.snapshot().revision).toBe(1);
    expect(alice.session.snapshot().failed).toHaveLength(0);
  });

  it("saves the local copy as a new flow when the log no longer holds the revisions after it", async () => {
    const server = new FakeServer(starterGraph());
    const copies: string[] = [];
    const alice = await client(server, copies);
    const bob = await client(server);

    bob.canvas.edit(setField(CHAT_INPUT, "sender_name", "Bob"));
    await save(bob);
    bob.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "Bob"));
    await save(bob);
    server.compactedThrough = server.head;

    await alice.session.pollNow();

    expect(copies).toHaveLength(1);
    expect(alice.session.snapshot().revision).toBe(server.head);
    expect(alice.canvas.field(CHAT_INPUT, "sender_name")).toBe("Bob");
  });

  it("does not show remote edits on the canvas during a history preview", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);

    alice.canvas.isPaused = true;
    const shown = alice.canvas.graph;
    bob.canvas.edit(setField(CHAT_INPUT, "sender_name", "Bob"));
    await save(bob);
    await alice.session.pollNow();
    expect(alice.canvas.graph).toBe(shown);

    alice.canvas.isPaused = false;
    alice.session.resume();
    expect(alice.canvas.field(CHAT_INPUT, "sender_name")).toBe("Bob");
  });

  it("copies the flow with the failed edits applied", async () => {
    const server = new FakeServer(starterGraph());
    const copies: string[] = [];
    const alice = await client(server, copies);
    const bob = await client(server);

    bob.canvas.edit(deleteNode(CHAT_OUTPUT));
    await save(bob);
    alice.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "kept"));
    await save(alice);
    expect(alice.session.snapshot().failed).toHaveLength(1);

    await alice.session.copyWithFailedEdits();
    const copy = JSON.parse(copies[0]) as Graph;
    const output = copy.nodes.find((node) => node.id === CHAT_OUTPUT);
    expect(output?.data.node.template.sender_name.value).toBe("kept");
  });

  it("reads the version token after its own edits are on the server", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);

    alice.canvas.edit(setField(CHAT_INPUT, "sender_name", "Alice"));
    alice.session.markDirty();
    const token = await alice.session.versionToken();

    expect(server.head).toBe(1);
    expect(token).toBe("token-1");
  });

  it("catches up when another session writes while it reads the token", async () => {
    const server = new FakeServer(starterGraph());
    const alice = await client(server);
    const bob = await client(server);
    let writes = 0;
    server.beforeTokenRead = async () => {
      if (writes++ > 0) return;
      bob.canvas.edit(setField(CHAT_OUTPUT, "sender_name", "Bob"));
      await save(bob);
    };

    const token = await alice.session.versionToken();

    expect(token).toBe("token-1");
    expect(alice.session.snapshot().revision).toBe(1);
    expect(alice.canvas.field(CHAT_OUTPUT, "sender_name")).toBe("Bob");
  });
});
