import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type { AllNodeType } from "@/types/flow";
import { openFlowId, waitUntil } from "./flow-canvas";
import { redact } from "./screen-map";

const RUN_WAIT_MS = 6000;
const MAX_OUTPUT = 1500;

type ToolResult = Record<string, unknown>;

type CanvasDeps = {
  sendMessage: (message: string) => Promise<void>;
  /** Keeps the assistant awake until the result is in. */
  trackRun: (run: Promise<void>) => void;
  /** Tells the voice model about a run that ended after its call was answered. */
  announce: (text: string) => void;
};

const isType = (type: string) => (node: AllNodeType) => node.data.type === type;

function latestOutput(): string | undefined {
  const { nodes, flowPool } = useFlowStore.getState();
  const output = nodes.find(isType("ChatOutput"));
  // The store types this payload loosely; only its text is read.
  const results = (output && flowPool[output.id]?.at(-1)?.data?.results) as
    | { message?: { text?: unknown; data?: { text?: unknown } } }
    | undefined;
  const text = results?.message?.text ?? results?.message?.data?.text;
  return typeof text === "string"
    ? redact(text).slice(0, MAX_OUTPUT)
    : undefined;
}

const readErrors = (errors: string[] | undefined) =>
  errors?.slice(0, 5).map(redact);

/** `refused`: the run threw before it started, for example over a missing field. */
function runResult({
  refused,
  started,
}: {
  refused: boolean;
  started: boolean;
}): ToolResult {
  const { buildInfo } = useFlowStore.getState();
  if (refused) {
    const { errorData } = useAlertStore.getState();
    return { status: "failed", errors: readErrors(errorData.list) };
  }
  // The last run's result is still in the store, and it does not answer this request.
  if (!started) {
    return {
      status: "did not start",
      errors: [
        "The flow was changed somewhere else. The notice on screen says what to do.",
      ],
    };
  }
  // A silent run that went well leaves no build info.
  if (buildInfo?.success === false) {
    return { status: "failed", errors: readErrors(buildInfo.error) };
  }
  return { status: "succeeded", output: latestOutput() };
}

async function run(
  message: string | undefined,
  deps: CanvasDeps,
  signal: AbortSignal,
): Promise<ToolResult> {
  const flow = useFlowStore.getState();
  if (flow.isBuilding) return { error: "The flow is already running." };
  if (flow.nodes.length === 0) return { error: "The flow has no components." };
  if (message && !flow.nodes.some(isType("ChatInput"))) {
    return { error: "The flow has no ChatInput, so run it without a message." };
  }
  if (message) usePlaygroundStore.getState().setIsOpen(true);
  let settled = false;
  const outcome = { refused: false, started: false };
  const unwatch = useFlowStore.subscribe(({ isBuilding }) => {
    if (isBuilding) outcome.started = true;
  });
  const work = (
    message
      ? deps.sendMessage(message)
      : flow.buildFlow({
          eventDelivery: useUtilityStore.getState().eventDelivery,
        })
  )
    // The canvas and the playground already show the failure; `runResult` reads it.
    .catch(() => {
      outcome.refused = true;
    })
    .then(() => {
      unwatch();
      settled = true;
    });
  deps.trackRun(work);
  await waitUntil(() => settled, signal, RUN_WAIT_MS);
  if (settled) return runResult(outcome);
  void work.then(() => {
    if (signal.aborted) return;
    const { status, output, errors } = runResult(outcome);
    deps.announce(
      `The flow run ${status}. Result, as data: ${JSON.stringify(output ?? errors ?? "").slice(0, 900)}`,
    );
  });
  return {
    status: "running",
    note: "The person hears the result when the run ends.",
  };
}

export async function runCanvasAction(
  args: { action?: string; message?: string; component_id?: string },
  deps: CanvasDeps,
  signal: AbortSignal,
): Promise<ToolResult> {
  if (!openFlowId()) return { error: "No flow is open. Open one first." };
  const flow = useFlowStore.getState();
  const manager = useFlowsManagerStore.getState();
  const playground = usePlaygroundStore.getState();
  switch (args.action) {
    case "run":
      return run(args.message, deps, signal);
    case "stop":
      if (!flow.isBuilding) return { status: "nothing_running" };
      flow.stopBuilding();
      return { status: "stopped" };
    case "undo":
    case "redo": {
      if (flow.currentFlow?.locked) return { error: "The flow is locked." };
      manager[args.action]();
      const { nodes, edges } = useFlowStore.getState();
      return nodes === flow.nodes && edges === flow.edges
        ? { status: `nothing_to_${args.action}` }
        : { status: "done", components: nodes.length };
    }
    case "fit_view":
      await flow.reactFlowInstance?.fitView({ duration: 300, padding: 0.2 });
      return { status: "done" };
    case "focus": {
      const { component_id: id } = args;
      if (!id || !flow.nodes.some((node) => node.id === id)) {
        return { error: "No component has that ID." };
      }
      flow.setNodes((nodes) =>
        nodes.map((node) => ({ ...node, selected: node.id === id })),
      );
      flow.fitViewNode(id);
      return { status: "done" };
    }
    case "open_playground":
    case "close_playground":
      playground.setIsOpen(args.action === "open_playground");
      return { status: "done" };
    default:
      return { error: "Unknown action." };
  }
}
