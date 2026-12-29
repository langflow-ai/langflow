import {
  type LiveCommand,
  type LiveEvent,
  parseLiveEvent,
} from "./live-events";

const ICE_GATHERING_LIMIT_MS = 1500;
const START_LIMIT_MS = 20_000;
const CLOSE_LIMIT_MS = 2000;
const METER_MS = 50;
const SPEAKING_LEVEL = 0.015;
const SPEAKING_HOLD_MS = 400;

type Handlers = {
  onEvent: (event: LiveEvent) => void;
  onSpeaking: (speaking: boolean) => void;
  /** The connection ended without a call to `close`. */
  onLost: () => void;
};

/** How loud the conversation is right now, read by the orb on every frame without a render. */
export const voiceLevel = { current: 0 };

const setLevel = (level: number) => {
  voiceLevel.current = Math.max(level, voiceLevel.current * 0.8);
};

function measure(
  stream: MediaStream,
  onLevel: (level: number) => void,
): () => void {
  const context = new AudioContext();
  const analyser = context.createAnalyser();
  analyser.fftSize = 512;
  context.createMediaStreamSource(stream).connect(analyser);
  const samples = new Float32Array(analyser.fftSize);
  const timer = setInterval(() => {
    analyser.getFloatTimeDomainData(samples);
    const power = samples.reduce((sum, sample) => sum + sample * sample, 0);
    onLevel(Math.sqrt(power / samples.length));
  }, METER_MS);
  return () => {
    clearInterval(timer);
    void context.close();
  };
}

/** One WebRTC call with the voice model: microphone up, speech down, events both ways. */
export class LiveConnection {
  private readonly peer = new RTCPeerConnection();
  private readonly channel = this.peer.createDataChannel("oai-events");
  private readonly audio = new Audio();
  private readonly meters: (() => void)[] = [];
  private ended = false;

  constructor(
    private readonly microphone: MediaStream,
    private readonly handlers: Handlers,
  ) {}

  async open(
    exchange: (offer: string) => Promise<string>,
    signal: AbortSignal,
  ): Promise<void> {
    const started = this.waitForStart(signal);
    this.meters.push(measure(this.microphone, setLevel));
    for (const track of this.microphone.getAudioTracks()) {
      this.peer.addTrack(track, this.microphone);
    }
    this.peer.ontrack = ({ track }) => this.play(new MediaStream([track]));
    // A slow server must not outlast the start limit with the microphone on.
    await Promise.race([this.negotiate(exchange, signal), started]);
    await started;
  }

  private async negotiate(
    exchange: (offer: string) => Promise<string>,
    signal: AbortSignal,
  ): Promise<void> {
    await this.peer.setLocalDescription(await this.peer.createOffer());
    await this.gatherCandidates();
    const answer = await exchange(this.peer.localDescription?.sdp ?? "");
    signal.throwIfAborted();
    await this.peer.setRemoteDescription({ type: "answer", sdp: answer });
  }

  send(command: LiveCommand): void {
    if (this.channel.readyState === "open") {
      this.channel.send(JSON.stringify(command));
    }
  }

  /** `silent` also holds the speech, for while another voice feature is in use. */
  setInput({ enabled, silent }: { enabled: boolean; silent: boolean }): void {
    for (const track of this.microphone.getAudioTracks()) {
      track.enabled = enabled;
    }
    this.audio.muted = silent;
  }

  close(): void {
    if (this.ended) return;
    this.ended = true;
    // The microphone light goes off now; the call stays up a moment so the provider can close it.
    for (const track of this.microphone.getTracks()) track.stop();
    this.audio.srcObject = null;
    for (const stop of this.meters) stop();
    voiceLevel.current = 0;
    if (this.channel.readyState !== "open") {
      this.peer.close();
      return;
    }
    const finish = () => this.peer.close();
    const timer = setTimeout(finish, CLOSE_LIMIT_MS);
    this.channel.onmessage = ({ data }) => {
      if (parseLiveEvent(data)?.type !== "session.closed") return;
      clearTimeout(timer);
      finish();
    };
    this.channel.send(
      JSON.stringify({ type: "session.close" } satisfies LiveCommand),
    );
  }

  private waitForStart(signal: AbortSignal): Promise<void> {
    return new Promise((resolve, reject) => {
      const timer = setTimeout(
        () => reject(new Error("The voice session did not start")),
        START_LIMIT_MS,
      );
      signal.addEventListener("abort", () => reject(signal.reason), {
        once: true,
      });
      let started = false;
      const lost = () => {
        clearTimeout(timer);
        if (!started) reject(new Error("The voice connection failed"));
        else if (!this.ended) this.handlers.onLost();
      };
      this.channel.onclose = lost;
      this.peer.onconnectionstatechange = () => {
        if (this.peer.connectionState === "failed") lost();
      };
      this.channel.onmessage = ({ data }) => {
        const event = parseLiveEvent(data);
        if (!event) return;
        if (event.type === "session.started") {
          started = true;
          clearTimeout(timer);
          resolve();
        }
        this.handlers.onEvent(event);
      };
    });
  }

  private gatherCandidates(): Promise<void> {
    if (this.peer.iceGatheringState === "complete") return Promise.resolve();
    return new Promise((resolve) => {
      const timer = setTimeout(resolve, ICE_GATHERING_LIMIT_MS);
      this.peer.onicegatheringstatechange = () => {
        if (this.peer.iceGatheringState !== "complete") return;
        clearTimeout(timer);
        resolve();
      };
    });
  }

  private play(stream: MediaStream): void {
    this.audio.srcObject = stream;
    this.audio.play().catch(() => {
      // The click that started the session allows playback; captions still show without it.
    });
    let lastLoud = Number.NEGATIVE_INFINITY;
    let speaking = false;
    const stop = measure(stream, (level) => {
      setLevel(level);
      if (level > SPEAKING_LEVEL) lastLoud = performance.now();
      const now = performance.now() - lastLoud < SPEAKING_HOLD_MS;
      if (now === speaking) return;
      speaking = now;
      this.handlers.onSpeaking(speaking);
    });
    this.meters.push(stop);
  }
}
