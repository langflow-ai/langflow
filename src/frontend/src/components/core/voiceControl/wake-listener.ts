import {
  getSpeechRecognition,
  type SpeechRecognition,
} from "@/utils/speech-recognition";
import { afterWakePhrase } from "./wake-phrase";

const RESTART_MS = 300;
const MAX_BACKOFF_STEPS = 7;
const QUIET_MS = 700;
const HAND_OVER_LIMIT_MS = 4000;

type OnDevice = SpeechRecognition & { processLocally?: boolean };
type SpeechOptions = { langs: string[]; processLocally: boolean };
type OnDeviceSupport = {
  available?: (options: SpeechOptions) => Promise<string>;
  install?: (options: SpeechOptions) => Promise<boolean>;
};
type Brands = { userAgentData?: { brands: { brand: string }[] } };

/** Asking other Chromium browsers and webviews for on-device speech can crash the tab. */
const mayAskForOnDevice = () =>
  (navigator as Brands).userAgentData?.brands.some(
    ({ brand }) => brand === "Google Chrome",
  ) ?? false;

/** On-device speech keeps the room private; without it the browser uses its own speech service. */
async function hasOnDeviceSpeech(): Promise<boolean> {
  if (!mayAskForOnDevice()) return false;
  const support = getSpeechRecognition() as OnDeviceSupport | undefined;
  const options = { langs: [speechLanguage()], processLocally: true };
  try {
    const state = await support?.available?.(options);
    if (state === "downloadable") {
      // Ready for the next time the assistant sleeps; nobody waits for the download.
      support?.install?.(options).catch(() => {});
    }
    return state === "available";
  } catch {
    return false;
  }
}

const speechLanguage = () => navigator.language || "en-US";

export const canListenForWake = () => !!getSpeechRecognition();

/** Listens in the browser for the wake phrase. Nothing is sent to the voice provider. */
export class WakeListener {
  private recognition: OnDevice | null = null;
  private restart: ReturnType<typeof setTimeout> | undefined;
  private failures = 0;
  private refused = false;
  private active = false;
  private onDevice = false;
  /** What followed the wake phrase; null until the phrase is heard. */
  private command: string | null = null;
  private changedAt = 0;

  constructor(private readonly onWake: () => void) {}

  /** Whether the wake phrase was said. */
  get woke(): boolean {
    return this.command !== null;
  }

  async start(): Promise<void> {
    this.active = true;
    this.onDevice = await hasOnDeviceSpeech();
    // The assistant may have been woken or hidden while the browser answered.
    if (this.active) this.listen();
  }

  stop(): void {
    this.active = false;
    clearTimeout(this.restart);
    this.recognition?.abort();
    this.recognition = null;
  }

  /** The command said in the same breath as the wake phrase, once the person pauses. */
  async handOver(): Promise<string> {
    const deadline = performance.now() + HAND_OVER_LIMIT_MS;
    while (
      performance.now() - this.changedAt < QUIET_MS &&
      performance.now() < deadline
    ) {
      await new Promise((resolve) => setTimeout(resolve, 50));
    }
    this.stop();
    return this.command ?? "";
  }

  private listen(): void {
    const Recognition = getSpeechRecognition();
    if (!this.active || !Recognition) return;
    const recognition: OnDevice = new Recognition();
    this.recognition = recognition;
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = speechLanguage();
    if (this.onDevice) recognition.processLocally = true;
    recognition.onresult = (event) => {
      this.failures = 0;
      const said = Array.from(
        event.results,
        (result) => result[0].transcript,
      ).join(" ");
      const command = afterWakePhrase(said);
      if (command === null) return;
      const woke = this.command === null;
      if (command !== this.command) this.changedAt = performance.now();
      this.command = command;
      if (woke) this.onWake();
    };
    recognition.onerror = ({ error }) => {
      if (error === "no-speech") return;
      this.refused = error === "not-allowed" || error === "service-not-allowed";
      this.failures = Math.min(this.failures + 1, MAX_BACKOFF_STEPS);
    };
    // The browser ends recognition after a while; the wake phrase must keep working.
    recognition.onend = () => {
      if (!this.active || this.command !== null) return;
      if (this.refused) return;
      this.restart = setTimeout(
        () => this.listen(),
        RESTART_MS * 2 ** this.failures,
      );
    };
    try {
      recognition.start();
    } catch {
      this.refused = true;
    }
  }
}
