import {
  getSpeechRecognition,
  type SpeechRecognition,
} from "@/utils/speech-recognition";
import { afterWakePhrase } from "./wake-phrase";

const RESTART_MS = 300;
const MAX_BACKOFF_STEPS = 7;
const QUIET_MS = 700;
const HAND_OVER_LIMIT_MS = 4000;

/** The phrase is English; a recognizer of another language writes it as something else. */
const PHRASE_LANGUAGE = "en-US";

type Recognizer = Omit<SpeechRecognition, "start"> & {
  start(microphone?: MediaStreamTrack): void;
};
const ownLanguage = () => navigator.language || PHRASE_LANGUAGE;

/** Two recognizers can share a microphone only as a track, which came before `available`. */
const canShareMicrophone = () => "available" in (getSpeechRecognition() ?? {});

export const canListenForWake = () => !!getSpeechRecognition();

/** One recognizer in one language, started again each time the browser ends it. */
class Ear {
  private recognition: Recognizer | null = null;
  private restart: ReturnType<typeof setTimeout> | undefined;
  private failures = 0;
  private refused = false;
  private active = true;

  constructor(
    private readonly lang: string,
    private readonly microphone: MediaStreamTrack | undefined,
    private readonly onHeard: (said: string) => void,
    private readonly mayRestart: () => boolean,
  ) {}

  start(): void {
    this.listen();
  }

  stop(): void {
    this.active = false;
    clearTimeout(this.restart);
    this.recognition?.abort();
    this.recognition = null;
  }

  private listen(): void {
    const Recognition = getSpeechRecognition();
    if (!this.active || !Recognition) return;
    const recognition = new Recognition() as Recognizer;
    this.recognition = recognition;
    recognition.continuous = true;
    recognition.interimResults = true;
    recognition.lang = this.lang;
    recognition.onresult = (event) => {
      this.failures = 0;
      this.onHeard(
        Array.from(event.results, (result) => result[0].transcript).join(" "),
      );
    };
    recognition.onerror = ({ error }) => {
      if (error === "no-speech") return;
      this.refused = error === "not-allowed" || error === "service-not-allowed";
      this.failures = Math.min(this.failures + 1, MAX_BACKOFF_STEPS);
    };
    // The browser ends recognition after a while; the wake phrase must keep working.
    recognition.onend = () => {
      if (!this.active || this.refused || !this.mayRestart()) return;
      this.restart = setTimeout(
        () => this.listen(),
        RESTART_MS * 2 ** this.failures,
      );
    };
    try {
      if (this.microphone) recognition.start(this.microphone);
      else recognition.start();
    } catch {
      this.refused = true;
    }
  }
}

/**
 * Listens in the browser for the wake phrase. Nothing is sent to the voice provider.
 * One recognizer hears the English phrase and another hears the request in the
 * person's language, because a recognizer understands one language at a time.
 */
export class WakeListener {
  private ears: Ear[] = [];
  private microphone: MediaStream | null = null;
  private active = false;
  private heardPhrase = false;
  /** What followed the phrase, in the person's language. */
  private command = "";
  private changedAt = 0;

  constructor(private readonly onWake: () => void) {}

  /** Whether the wake phrase was said. */
  get woke(): boolean {
    return this.heardPhrase;
  }

  async start(): Promise<void> {
    this.active = true;
    const own = ownLanguage();
    let languages = [own];
    if (!/^en\b/i.test(own)) {
      languages = canShareMicrophone()
        ? [PHRASE_LANGUAGE, own]
        : [PHRASE_LANGUAGE];
    }
    if (languages.length > 1 && !(await this.openMicrophone())) return;
    const track = this.microphone?.getAudioTracks()[0];
    this.ears = languages.map(
      (lang) =>
        new Ear(
          lang,
          track,
          (said) => this.hear(said, lang === own),
          () => !this.heardPhrase,
        ),
    );
    for (const ear of this.ears) ear.start();
  }

  stop(): void {
    this.active = false;
    for (const ear of this.ears) ear.stop();
    for (const track of this.microphone?.getTracks() ?? []) track.stop();
    this.microphone = null;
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
    return this.command;
  }

  private async openMicrophone(): Promise<boolean> {
    let microphone: MediaStream;
    try {
      microphone = await navigator.mediaDevices.getUserMedia({ audio: true });
    } catch {
      return false;
    }
    this.microphone = microphone;
    if (!this.active) this.stop();
    return this.active;
  }

  private hear(said: string, inOwnLanguage: boolean): void {
    const command = afterWakePhrase(said);
    if (this.heardPhrase) this.changedAt = performance.now();
    if (command === null) return;
    if (inOwnLanguage) this.command = command;
    if (this.heardPhrase) return;
    this.heardPhrase = true;
    this.changedAt = performance.now();
    this.onWake();
  }
}
