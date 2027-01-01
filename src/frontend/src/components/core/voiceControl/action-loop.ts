import type {
  ActionItem,
  ActionStep,
} from "@/controllers/API/queries/voice-control/voice-control-api";
import type { BackendEvent } from "./live-events";

/** The transcript of the request can arrive just after the request itself. */
const WORDS_LIMIT_MS = 1200;
const WORDS_POLL_MS = 50;
/** A model that never finishes would keep spending. */
const MAX_STEPS = 40;
const KEPT_CHARS = 200_000;
const KEPT_ITEMS = 200;
/** What the server takes for one result. */
const OUTPUT_CHARS = 40_000;
const FAILED =
  "The action model did not answer, so the work stopped. Say so in one short sentence and suggest choosing another action model in the assistant's menu.";
const TOO_LONG =
  "The work took too many steps and stopped before the end. Say so in one short sentence.";
const FINISHED = "The work is finished.";

type Speaker = "Person" | "Assistant" | "App";

export type ActionLoopDeps = {
  decide: (items: ActionItem[], signal: AbortSignal) => Promise<ActionStep>;
  /** Tells the session what the voice provider would have told it about a model of its own. */
  emit: (key: string, event: BackendEvent) => void;
  /** Gives the outcome to the voice model, as the answer to its request. */
  speak: (delegationId: string | null, content: string) => void;
};

/** Runs an action model the voice provider does not run: one request at a time, step by step. */
export class ActionLoop {
  private items: ActionItem[] = [];
  private words: { speaker: Speaker; text: string }[] = [];
  private answerTo: string | null = null;
  private running = false;
  private halted = false;
  /** Someone spoke to the assistant again while it worked. */
  private again = false;
  private steps = 0;
  private runs = 0;
  private asking: AbortController | null = null;

  constructor(private readonly deps: ActionLoopDeps) {}

  hear(speaker: Speaker, text: string): void {
    const last = this.words.at(-1);
    if (last?.speaker === speaker && speaker !== "App") last.text += text;
    else this.words.push({ speaker, text });
  }

  /** The voice model handed a request over, or the person's words arrived as text. */
  request(delegationId: string | null): void {
    this.answerTo = delegationId;
    if (!this.running) {
      void this.start();
      return;
    }
    this.again = true;
    // Nothing is lost by asking again with the new words, and a "stop" is heard at once.
    this.asking?.abort();
  }

  result(callId: string, name: string, output: string): void {
    this.items.push({
      role: "tool",
      call_id: callId,
      name,
      output: output.slice(0, OUTPUT_CHARS),
    });
  }

  /** Every result of the last step is in. */
  resume(): void {
    if (this.halted) this.finish();
    else void this.step();
  }

  /** The person stopped the work. Calls that wait still report, which keeps the record complete. */
  stop(): void {
    this.halted = this.running;
    this.again = false;
    this.asking?.abort();
  }

  /** The conversation is over. */
  close(): void {
    this.stop();
    this.running = true;
  }

  private get key(): string {
    return `action-${this.runs}`;
  }

  private start(): Promise<void> {
    this.running = true;
    this.halted = false;
    this.again = false;
    this.steps = 0;
    this.runs += 1;
    this.forgetOldest();
    return this.step();
  }

  private async step(): Promise<void> {
    this.deps.emit(this.key, { type: "response.created" });
    this.again = false;
    await this.waitForWords();
    if (this.halted) return this.finish();
    this.takeWords();
    this.steps += 1;
    if (this.steps > MAX_STEPS) return this.finish(TOO_LONG);
    this.asking = new AbortController();
    let step: ActionStep;
    try {
      step = await this.deps.decide([...this.items], this.asking.signal);
    } catch {
      if (this.halted) return this.finish();
      return this.again ? this.step() : this.finish(FAILED);
    } finally {
      this.asking = null;
    }
    if (this.halted) return this.finish();
    this.items.push({ role: "assistant", message: step.message });
    if (step.calls.length === 0) {
      return this.again ? this.step() : this.finish(step.text || FINISHED);
    }
    for (const call of step.calls) {
      this.deps.emit(this.key, {
        type: "response.output_item.done",
        item: { type: "function_call", ...call },
      });
    }
    this.deps.emit(this.key, { type: "response.completed" });
  }

  private finish(outcome?: string): void {
    const again = this.again;
    this.running = false;
    this.deps.emit(this.key, { type: "response.completed" });
    if (outcome) this.deps.speak(this.answerTo, outcome);
    if (again) void this.start();
  }

  private async waitForWords(): Promise<void> {
    const resumes = this.items.at(-1)?.role === "tool";
    const limit = performance.now() + WORDS_LIMIT_MS;
    while (
      !resumes &&
      !this.halted &&
      !this.words.some(({ speaker }) => speaker === "Person") &&
      performance.now() < limit
    ) {
      await new Promise((resolve) => setTimeout(resolve, WORDS_POLL_MS));
    }
  }

  private takeWords(): void {
    const lines = this.words
      .map(({ speaker, text }) => `${speaker}: ${text.trim()}`)
      .join("\n")
      .slice(-OUTPUT_CHARS);
    this.words = [];
    const last = this.items.at(-1);
    if (lines) this.items.push({ role: "user", text: lines });
    else if (!last || last.role === "assistant") {
      this.items.push({
        role: "user",
        text: "App: The person made a request, but its words were not heard. Ask them to repeat it.",
      });
    }
  }

  /** Drops the oldest requests whole, so that no tool result stays without its call. */
  private forgetOldest(): void {
    const size = () => JSON.stringify(this.items).length;
    while (this.items.length > KEPT_ITEMS || size() > KEPT_CHARS) {
      const next = this.items.findIndex(
        (item, index) => index > 0 && item.role === "user",
      );
      this.items = next < 0 ? [] : this.items.slice(next);
    }
  }
}
