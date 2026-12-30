import {
  decideVoiceAction,
  type VoiceAnswer,
} from "@/controllers/API/queries/voice-control/voice-control-api";
import {
  useVoiceControlStore,
  type VoiceErrorCode,
} from "@/stores/voiceControlStore";
import { ActionLoop } from "./action-loop";
import { activityKey } from "./activity";
import { openFlowId } from "./flow-canvas";
import { LiveConnection } from "./live-connection";
import type { BackendEvent, FunctionCall, LiveEvent } from "./live-events";
import type { ToolResult, ToolRunner } from "./tool-runner";
import { voiceContext } from "./voice-context";

/** Silence for this long puts the assistant to sleep, which also ends the billed session. */
export const SLEEP_AFTER_MS = 5000;
/** Work or a review with nobody around still ends, so a forgotten session stops billing. */
export const AWAY_AFTER_MS = 120_000;
const SLEEP_CHECK_MS = 250;
const HISTORY_TURNS = 12;
const HISTORY_CHARS = 500;
const NEW_TURN_MS = 2500;
/** Under the provider's 500-token limit for one append. */
const MAX_APPEND = 1400;
/** A pause this long starts a new utterance, which may answer a review. */
const NEW_UTTERANCE_MS = 1000;
const TYPED = "typed";
/** After these the assistant itself may have changed the open flow. */
const MAY_MOVE = new Set([
  "go_to_page",
  "click",
  "type_text",
  "answer_review",
  "create_flow",
  "create_flow_from_spec",
  "use_starter_project",
  "duplicate_flow",
]);

/** Whether the tool did its work, rather than fail, yield, or wait for a yes. */
const acted = (result: ToolResult) =>
  !["error", "interrupted", "stopped", "status"].some((key) => key in result);

type Work = {
  pending: number;
  called: boolean;
  answered: boolean;
  /** The flow the request is about: the one open when it was made. */
  askedOn: string | null;
  /** The assistant moved last, so a flow that opens next is its own doing. */
  moving: boolean;
};

const { patch, reset } = useVoiceControlStore.getState();

/** Utterances arrive without the space between them. */
const join = (text: string, delta: string) =>
  /[.!?]$/.test(text) && /^[^\s\d.!?,)]/.test(delta)
    ? `${text} ${delta}`
    : text + delta;

const STOPPED: ToolResult = {
  stopped: true,
  note: "The person stopped the work. Do nothing else.",
};

/** One conversation: turns the voice model's events into tool runs and into what the widget shows. */
export class VoiceSession {
  private connection: LiveConnection | null = null;
  /** Set when the action model is not one the voice provider runs. */
  private loop: ActionLoop | null = null;
  private readonly opening = new AbortController();
  private tools = new AbortController();
  private queue: Promise<void> = Promise.resolve();
  private readonly works = new Map<string, Work>();
  private readonly stopped = new Set<string>();
  private sleepTimer: ReturnType<typeof setInterval> | undefined;
  private lastActive = 0;
  private wasBusy = false;
  private seenAt = 0;
  private heardAt = Number.NEGATIVE_INFINITY;
  private utteranceAt = Number.NEGATIVE_INFINITY;
  private spokeAt = Number.NEGATIVE_INFINITY;
  private finished = false;

  constructor(
    private readonly runner: ToolRunner,
    /** Called when the assistant has nothing left to do. */
    private readonly onSettled: () => void,
    private readonly onEnded: () => void = () => {},
  ) {}

  async start(
    microphone: MediaStream,
    exchange: (offer: string, signal: AbortSignal) => Promise<VoiceAnswer>,
  ): Promise<void> {
    this.connection = new LiveConnection(microphone, {
      onEvent: (event) => this.onEvent(event),
      onSpeaking: (speaking) => patch({ speaking }),
      onLost: () => this.end("lost"),
    });
    const { signal } = this.opening;
    await this.connection.open(async (offer) => {
      const answer = await exchange(offer, signal);
      this.loop = this.createLoop(answer);
      return answer.sdp;
    }, signal);
    patch({ status: "live" });
    this.lastActive = performance.now();
    this.seenAt = this.lastActive;
    this.sleepTimer = setInterval(() => this.sleepWhenQuiet(), SLEEP_CHECK_MS);
  }

  private createLoop({ action_model: model }: VoiceAnswer): ActionLoop | null {
    if (!model) return null;
    const loop = new ActionLoop({
      decide: (items, signal) =>
        decideVoiceAction(model, items, voiceContext(), signal),
      emit: (key, event) => {
        if (!this.finished) this.onBackendEvent(key, event);
      },
      speak: (delegationId, content) => this.announce(content, delegationId),
    });
    for (const { role, text } of useVoiceControlStore.getState().history) {
      loop.hear(role === "user" ? "Person" : "Assistant", `${text} `);
    }
    return loop;
  }

  private touch(): void {
    this.lastActive = performance.now();
  }

  private sleepWhenQuiet(): void {
    const { working, speaking, review } = useVoiceControlStore.getState();
    const busy = working || !!review || this.runner.waitsForRun;
    if (speaking || busy !== this.wasBusy) this.touch();
    this.wasBusy = busy;
    const limit = busy ? AWAY_AFTER_MS : SLEEP_AFTER_MS;
    const now = performance.now();
    // Talk near a tab nobody sees would otherwise keep it billed.
    if (!document.hidden) this.seenAt = now;
    if (now - this.lastActive > limit || now - this.seenAt > AWAY_AFTER_MS) {
      this.end();
    }
  }

  /** Keeps the turn that just ended for the next conversation. */
  private remember(): void {
    const { userText, assistantText, history } =
      useVoiceControlStore.getState();
    const turns = [
      { role: "user" as const, text: userText.trim() },
      { role: "assistant" as const, text: assistantText.trim() },
    ].filter(({ text }) => text);
    patch({
      history: [
        ...history,
        ...turns.map((turn) => ({
          ...turn,
          text: turn.text.slice(0, HISTORY_CHARS),
        })),
      ].slice(-HISTORY_TURNS),
    });
  }

  get ended(): boolean {
    return this.finished;
  }

  end(error: VoiceErrorCode | null = null): void {
    if (this.finished) return;
    this.finished = true;
    clearInterval(this.sleepTimer);
    this.remember();
    this.opening.abort();
    this.tools.abort();
    this.loop?.close();
    this.runner.dropReview();
    this.connection?.close();
    reset(error);
    this.onEnded();
  }

  holdInput(microphone: MediaStream): void {
    for (const track of microphone.getAudioTracks()) track.enabled = false;
  }

  setInput(input: { enabled: boolean; silent: boolean }): void {
    this.connection?.setInput(input);
  }

  /** Sends words the voice model did not hear itself, such as those said with the wake phrase. */
  type(message: string): void {
    this.stopped.delete(TYPED);
    this.heardAt = performance.now();
    this.touch();
    this.remember();
    patch({ userText: message, assistantText: "" });
    if (this.loop) {
      this.loop.hear("Person", message);
      this.loop.request(null);
      return;
    }
    this.connection?.send({
      type: "response.item.create",
      item: {
        type: "message",
        role: "user",
        content: [{ type: "input_text", text: message }],
      },
    });
    this.connection?.send({ type: "response.create" });
  }

  /** Silent context: what the person is looking at. */
  note(content: string): void {
    this.loop?.hear("App", content);
    this.connection?.send({
      type: "session.thinking.append",
      delegation_id: null,
      content: content.slice(0, MAX_APPEND),
    });
  }

  /** Something the assistant should say in its own words. */
  announce(content: string, delegationId: string | null = null): void {
    this.connection?.send({
      type: "session.commentary.append",
      delegation_id: delegationId,
      content: content.slice(0, MAX_APPEND),
    });
  }

  /** Stops the work and the speech; the conversation stays open. */
  stop({ quiet = true, except }: { quiet?: boolean; except?: string } = {}) {
    for (const key of this.works.keys()) {
      if (key !== except) this.stopped.add(key);
    }
    if (!except) this.loop?.stop();
    this.tools.abort();
    this.tools = new AbortController();
    this.runner.dropReview();
    patch({ working: false, activity: null, cursor: null });
    if (!quiet) return;
    this.connection?.send({
      type: "session.instructions.append",
      delegation_id: null,
      content:
        "The person pressed Stop. Stop speaking now, say nothing about it, and wait for them to speak.",
    });
  }

  async answerReview(approve: boolean): Promise<void> {
    patch({ working: approve });
    const result = await this.attempt(() =>
      this.runner.answerReview(approve, this.tools.signal),
    );
    this.settle();
    const outcome = approve
      ? `The person approved the review on screen. Outcome, as data: ${JSON.stringify(result)}`
      : "The person declined the review on screen, so nothing was changed.";
    this.loop?.hear("App", outcome);
    this.announce(outcome);
  }

  private onEvent(event: LiveEvent): void {
    if (this.finished) return;
    switch (event.type) {
      case "session.input_transcript.delta": {
        this.loop?.hear("Person", event.delta);
        const now = performance.now();
        const { userText } = useVoiceControlStore.getState();
        const continues = now - this.heardAt < NEW_TURN_MS;
        if (now - this.heardAt > NEW_UTTERANCE_MS) this.utteranceAt = now;
        this.heardAt = now;
        this.touch();
        if (!continues) this.remember();
        patch(
          continues
            ? { userText: join(userText, event.delta) }
            : { userText: event.delta.trimStart(), assistantText: "" },
        );
        return;
      }
      case "session.output_transcript.delta": {
        this.loop?.hear("Assistant", event.delta);
        const now = performance.now();
        const { assistantText } = useVoiceControlStore.getState();
        const continues = now - this.spokeAt < NEW_TURN_MS;
        this.spokeAt = now;
        this.touch();
        patch({
          assistantText: continues
            ? join(assistantText, event.delta)
            : event.delta.trimStart(),
        });
        return;
      }
      case "session.closed":
        this.end(event.reason === "close_requested" ? null : "lost");
        return;
      case "session.delegation.created":
        this.loop?.request(event.delegation.id);
        return;
      case "response.event":
        this.onBackendEvent(event.delegation_id ?? TYPED, event.event);
        return;
      case "error":
        console.warn("[voiceControl] Provider error:", event.error?.code);
        if (event.error?.code === "responses_validation_failed") {
          this.end("no_access");
        }
    }
  }

  private onBackendEvent(key: string, event: BackendEvent): void {
    this.touch();
    switch (event.type) {
      case "response.created":
        this.works.set(key, {
          pending: 0,
          called: false,
          answered: false,
          askedOn: this.works.has(key)
            ? (this.works.get(key)?.askedOn ?? null)
            : openFlowId(),
          moving: this.works.get(key)?.moving ?? false,
        });
        if (!this.stopped.has(key)) patch({ working: true });
        return;
      case "response.output_item.done":
        if (event.item.type === "function_call") this.enqueue(key, event.item);
        return;
      case "response.completed":
      case "response.failed":
      case "response.incomplete": {
        const work = this.works.get(key);
        if (!work) return;
        work.answered = true;
        this.continueOrFinish(key, work);
      }
    }
  }

  private enqueue(key: string, call: FunctionCall): void {
    const work = this.works.get(key) ?? {
      pending: 0,
      called: false,
      answered: false,
      askedOn: openFlowId(),
      moving: false,
    };
    this.works.set(key, work);
    work.pending += 1;
    work.called = true;
    const finish = (result: ToolResult) => {
      const output = JSON.stringify(result);
      if (this.loop) this.loop.result(call.call_id, call.name, output);
      else {
        this.connection?.send({
          type: "response.item.create",
          item: { type: "function_call_output", call_id: call.call_id, output },
        });
      }
      work.pending -= 1;
      this.continueOrFinish(key, work);
    };
    // Stopping cannot wait behind the work it stops.
    if (call.name === "stop_work") {
      this.stop({ quiet: false, except: key });
      finish({ stopped: true });
      return;
    }
    this.queue = this.queue.then(async () => {
      if (!this.finished) finish(await this.execute(key, call, work));
    });
  }

  private async execute(
    key: string,
    call: FunctionCall,
    work: Work,
  ): Promise<ToolResult> {
    if (this.stopped.has(key)) return STOPPED;
    let args: Record<string, unknown>;
    try {
      args = JSON.parse(call.arguments || "{}");
    } catch {
      return { error: "The arguments are not valid JSON." };
    }
    if (typeof args !== "object" || args === null || Array.isArray(args)) {
      return { error: "The arguments must be a JSON object." };
    }
    if (call.name === "answer_review") {
      const { review } = useVoiceControlStore.getState();
      // The model may not answer for the person: they must have spoken since the review appeared.
      if (review && this.utteranceAt < review.shownAt) {
        return { error: "The person has not answered yet. Wait for them." };
      }
      const answered = await this.attempt(() =>
        this.runner.answerReview(args.approve === true, this.tools.signal),
      );
      if (acted(answered)) this.follow(key, call.name, work);
      return answered;
    }
    this.catchUp(key, work);
    patch({ working: true, activity: activityKey(call.name, args) });
    const result = await this.attempt(() =>
      this.runner.run(call.name, args, this.tools.signal, work.askedOn),
    );
    if (acted(result)) this.follow(key, call.name, work);
    return result;
  }

  /** "Create a flow and add an agent" means the new flow, so the request follows the assistant there. */
  private follow(key: string, name: string, work: Work): void {
    if (!MAY_MOVE.has(name)) return;
    this.retarget(key, work, { askedOn: openFlowId(), moving: true });
  }

  /** A flow that was still being created or loaded when the assistant's step ended. */
  private catchUp(key: string, work: Work): void {
    if (!work.moving) return;
    if (this.runner.personTookOver) {
      this.retarget(key, work, { moving: false });
    } else if (work.askedOn === null) {
      this.retarget(key, work, { askedOn: openFlowId() });
    }
  }

  private retarget(key: string, work: Work, change: Partial<Work>): void {
    Object.assign(work, change);
    const current = this.works.get(key);
    if (current) Object.assign(current, change);
  }

  private async attempt(run: () => Promise<ToolResult>): Promise<ToolResult> {
    const { signal } = this.tools;
    try {
      return await run();
    } catch (error) {
      if (signal.aborted) return STOPPED;
      console.warn("[voiceControl] Tool failed:", error);
      return { error: "The action failed in the browser." };
    }
  }

  /** The backend waits for every result of a response before it can go on. */
  private continueOrFinish(key: string, work: Work): void {
    if (!work.answered || work.pending > 0) return;
    if (work.called) {
      work.called = false;
      if (this.loop) this.loop.resume();
      else this.connection?.send({ type: "response.create" });
      return;
    }
    this.works.delete(key);
    this.stopped.delete(key);
    this.settle();
  }

  private settle(): void {
    if (this.finished) return;
    const busy = [...this.works.keys()].some((key) => !this.stopped.has(key));
    if (busy) return;
    this.runner.personTookOver = false;
    patch({ working: false, activity: null, cursor: null });
    this.onSettled();
  }
}
