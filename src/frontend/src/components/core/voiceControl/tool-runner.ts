import axios from "axios";
import {
  getFlowName,
  runVoiceTool,
} from "@/controllers/API/queries/voice-control/voice-control-api";
import { agentPagePath } from "@/hooks/flows/agent-page-paths";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useUtilityStore } from "@/stores/utilityStore";
import { useVoiceControlStore } from "@/stores/voiceControlStore";
import { runCanvasAction } from "./canvas-tool";
import {
  type ApplyFlow,
  openFlowId,
  paintOpenFlow,
  refreshFlowLists,
  routeFlowId,
  saveOpenEdits,
  waitUntil,
} from "./flow-canvas";
import {
  isConsequential,
  isSecretField,
  lookAtScreen,
  nameOf,
  press,
  resolveRef,
  scrollScreen,
  submitButtonOf,
  submitField,
  typeInto,
} from "./screen-map";

export type ToolResult = Record<string, unknown>;
type Args = Record<string, unknown>;

export type RunnerDeps = {
  navigate: (path: string) => void;
  saveFlow: () => Promise<void>;
  applyFlow: ApplyFlow;
  sendMessage: (message: string) => Promise<void>;
  announce: (text: string) => void;
};

const CURSOR_TRAVEL_MS = 260;
const SETTLE_MS = 250;
const REVIEW_LIMIT_MS = 60_000;
const OPENS_ITS_FLOW = new Set([
  "create_flow",
  "create_flow_from_spec",
  "use_starter_project",
  "duplicate_flow",
]);

const MOVED: ToolResult = {
  error:
    "The person opened another flow since they asked, so nothing was done. Ask which flow they mean.",
};
const REVIEW_OPEN: ToolResult = {
  error:
    "Another review is still on screen, so nothing was done. Get the person's answer to it first, then try this again.",
};
const KEPT_EDITS =
  "The change is saved, but the person edited the canvas meanwhile, so it is not shown. They must resolve the conflict.";

const text = (value: unknown) => (typeof value === "string" ? value : "");
const pause = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));
const patch = useVoiceControlStore.getState().patch;

/** Runs the assistant's tool calls one at a time, in this tab and with the person's own access. */
export class ToolRunner {
  /** Set when the person clicks or types while the assistant works; the next screen action yields. */
  personTookOver = false;
  private pendingReview: {
    run: (signal: AbortSignal) => Promise<ToolResult>;
    timer: ReturnType<typeof setTimeout>;
  } | null = null;
  private reviewId = 0;
  private runs = 0;

  constructor(private readonly deps: () => RunnerDeps) {}

  get waitsForRun(): boolean {
    return this.runs > 0;
  }

  async run(
    name: string,
    args: Args,
    signal: AbortSignal,
    /** The flow that was open when the person asked. */
    askedOn: string | null,
  ): Promise<ToolResult> {
    switch (name) {
      case "go_to_page":
        return this.goToPage(text(args.page), text(args.flow_id), signal);
      case "canvas":
        if (askedOn !== openFlowId()) return MOVED;
        return runCanvasAction(
          args,
          {
            ...this.deps(),
            trackRun: (run) => {
              this.runs += 1;
              void run.finally(() => {
                this.runs -= 1;
              });
            },
          },
          signal,
        );
      case "look_at_screen":
        return this.look();
      case "click":
      case "type_text":
      case "scroll":
        return this.actOnScreen(name, args, signal);
      default:
        return this.runFlowTool(name, args, signal, askedOn);
    }
  }

  /** The review on screen, answered by a click or by speech. */
  async answerReview(
    approve: boolean,
    signal: AbortSignal,
  ): Promise<ToolResult> {
    const review = this.pendingReview;
    this.dropReview();
    if (!review) return { error: "No review is waiting." };
    return approve ? review.run(signal) : { status: "declined" };
  }

  dropReview(): void {
    if (this.pendingReview) clearTimeout(this.pendingReview.timer);
    this.pendingReview = null;
    patch({ review: null });
  }

  private askReview(
    action: string,
    run: (signal: AbortSignal) => Promise<ToolResult>,
  ): ToolResult {
    // Replacing it would turn a click meant for the first question into a yes to the second.
    if (this.pendingReview) return REVIEW_OPEN;
    this.pendingReview = {
      run,
      timer: setTimeout(() => this.dropReview(), REVIEW_LIMIT_MS),
    };
    this.reviewId += 1;
    patch({
      review: { id: this.reviewId, action, shownAt: performance.now() },
    });
    return {
      status: "waiting_for_review",
      action,
      note: "Nothing happened yet. Ask the person to confirm.",
    };
  }

  private async goToPage(
    page: string,
    flowId: string,
    signal: AbortSignal,
  ): Promise<ToolResult> {
    const path = agentPagePath(page, flowId || null, {
      evals: useUtilityStore.getState().featureFlags.evals === true,
    });
    if (!path) return { error: "This Langflow has no such page." };
    this.deps().navigate(path);
    const opened = await waitUntil(
      () =>
        page === "flow"
          ? openFlowId() === flowId
          : window.location.pathname.includes(path),
      signal,
    );
    return opened ? { opened: page } : { error: "The page did not open." };
  }

  private look(): ToolResult {
    const flow = useFlowStore.getState();
    return {
      path: window.location.pathname,
      ...(openFlowId() && {
        open_flow: {
          id: flow.currentFlow?.id,
          name: flow.currentFlow?.name,
          components: flow.nodes.map((node) => node.id).slice(0, 60),
          selected: flow.nodes
            .filter((node) => node.selected)
            .map((node) => node.id),
        },
      }),
      ...lookAtScreen(),
    };
  }

  private async actOnScreen(
    name: string,
    args: Args,
    signal: AbortSignal,
  ): Promise<ToolResult> {
    if (this.personTookOver) {
      this.personTookOver = false;
      return { interrupted: true, note: "The person is using the screen." };
    }
    const element = args.ref ? resolveRef(text(args.ref)) : null;
    if (args.ref && !element) {
      return { error: "That control left the screen. Look again." };
    }
    if (name === "scroll") {
      const direction = text(args.direction) as "up" | "down";
      return { scrolled: scrollScreen(direction, element) };
    }
    if (!element) return { error: "A ref is required." };
    await this.pointAt(element);
    signal.throwIfAborted();
    if (name === "click") {
      return isConsequential(element)
        ? this.askReview(nameOf(element), (next) => this.click(element, next))
        : this.click(element, signal);
    }
    if (isSecretField(element)) {
      return { error: "Only the person may fill a secret. Ask them to." };
    }
    if (!typeInto(element, text(args.text))) {
      return { error: "That control does not take text." };
    }
    if (args.submit !== true) return { typed: true };
    const submit = submitButtonOf(element);
    if (submit && isConsequential(submit)) {
      return this.askReview(nameOf(submit), (next) => this.click(submit, next));
    }
    submitField(element);
    await pause(SETTLE_MS);
    return { typed: true, submitted: true };
  }

  private async pointAt(element: Element): Promise<void> {
    const { left, top, width, height } = element.getBoundingClientRect();
    patch({ cursor: { x: left + width / 2, y: top + height / 2 } });
    if (!matchMedia("(prefers-reduced-motion: reduce)").matches) {
      await pause(CURSOR_TRAVEL_MS);
    }
  }

  private async click(
    element: Element,
    signal: AbortSignal,
  ): Promise<ToolResult> {
    if (!element.isConnected) return { error: "That control is gone." };
    press(element);
    await pause(SETTLE_MS);
    const loaded = await waitUntil(
      () => !routeFlowId() || routeFlowId() === openFlowId(),
      signal,
    );
    return {
      clicked: true,
      path: window.location.pathname,
      ...(!loaded && { note: "The flow is still loading." }),
    };
  }

  private async runFlowTool(
    name: string,
    args: Args,
    signal: AbortSignal,
    target: string | null,
    approved = false,
  ): Promise<ToolResult> {
    const { saveFlow, applyFlow, navigate } = this.deps();
    if (!(await saveOpenEdits(saveFlow))) {
      return {
        error:
          "The open flow has edits that conflict with another save. The person must resolve them first.",
      };
    }
    let outcome: Awaited<ReturnType<typeof runVoiceTool>>;
    try {
      outcome = await runVoiceTool(
        name,
        {
          arguments: args,
          approved,
          ...(target && {
            open_flow_id: target,
            on_canvas: target === openFlowId(),
          }),
        },
        signal,
      );
    } catch (error) {
      // A cancelled request may still have saved, so the canvas shows what the server holds.
      if (signal.aborted && target) await paintOpenFlow(target, applyFlow);
      signal.throwIfAborted();
      if (axios.isAxiosError(error) && error.response) {
        if (error.response.data?.detail?.code === "review_required") {
          // The target is fixed now: the person approves this flow, not the one open later.
          const fixed = { ...(target && { flow_id: target }), ...args };
          const action = await this.reviewText(name, fixed);
          signal.throwIfAborted();
          return this.askReview(action, (next) =>
            this.runFlowTool(name, fixed, next, target, true),
          );
        }
        return { error: `Refused with HTTP ${error.response.status}.` };
      }
      return { error: "Langflow could not be reached." };
    }
    const { flow_id: flowId, changed, is_error: failed } = outcome;
    const result: ToolResult = failed
      ? { error: outcome.result }
      : { result: outcome.result };
    if (!changed) return result;
    refreshFlowLists();
    if (failed || !flowId) {
      if (target) await paintOpenFlow(target, applyFlow);
      return result;
    }
    if (name === "delete_flow") {
      const { flows, setFlows } = useFlowsManagerStore.getState();
      if (flowId === openFlowId()) navigate("/flows");
      if (flows) setFlows(flows.filter((flow) => flow.id !== flowId));
    } else if (OPENS_ITS_FLOW.has(name)) {
      return {
        ...result,
        ...(await this.goToPage("flow", flowId, signal)),
      };
    } else if (!(await paintOpenFlow(flowId, applyFlow))) {
      return { ...result, note: KEPT_EDITS };
    }
    return result;
  }

  /** Names the flow, because nobody can check an id before saying yes. */
  private async reviewText(name: string, args: Args): Promise<string> {
    const id = text(args.flow_id);
    const known =
      useFlowsManagerStore.getState().flows?.find((flow) => flow.id === id) ??
      useFlowStore.getState().currentFlow;
    const flowName =
      known?.id === id ? known.name : await getFlowName(id).catch(() => id);
    return `${name.replaceAll("_", " ")}: ${flowName}`;
  }
}
