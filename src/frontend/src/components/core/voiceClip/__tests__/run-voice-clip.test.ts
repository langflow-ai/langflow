import { REPLY_QUIET_MS, runVoiceClip } from "../run-voice-clip";

jest.mock("@/controllers/API/api", () => ({ api: { post: jest.fn() } }));
jest.mock("@/controllers/API/helpers/constants", () => ({ getURL: () => "" }));
jest.mock("@/contexts", () => ({ queryClient: {} }));

class FakeChannel {
  readyState = "open";
  sent: Record<string, unknown>[] = [];
  onmessage: ((m: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  set onopen(fn: () => void) {
    // The call is up as soon as the browser listens for it.
    queueMicrotask(fn);
  }
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  emit(event: object) {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}

let channel: FakeChannel;
let peer: FakePeer;
const remoteStream = {};

class FakePeer {
  iceGatheringState = "complete";
  localDescription = { sdp: "offer-sdp" };
  tracks: unknown[] = [];
  ontrack: ((e: { streams: unknown[] }) => void) | null = null;
  close = jest.fn();
  constructor() {
    peer = this;
  }
  addTrack(track: unknown) {
    this.tracks.push(track);
  }
  createDataChannel() {
    channel = new FakeChannel();
    return channel;
  }
  async createOffer() {
    return { type: "offer", sdp: "offer-sdp" };
  }
  async setLocalDescription() {}
  async setRemoteDescription() {
    this.ontrack?.({ streams: [remoteStream] });
  }
}

const CLIP_MS = 1000;
class FakeAudioContext {
  async decodeAudioData() {
    return { duration: CLIP_MS / 1000 };
  }
  createMediaStreamDestination() {
    return { stream: { getAudioTracks: () => ["clip-track"] } };
  }
  createBufferSource() {
    const source = {
      buffer: null,
      onended: null as (() => void) | null,
      connect: jest.fn(),
      start: () => setTimeout(() => source.onended?.(), CLIP_MS),
    };
    return source;
  }
  close = jest.fn().mockResolvedValue(undefined);
}

class FakeRecorder {
  state = "inactive";
  ondataavailable: ((e: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  constructor(public stream: unknown) {}
  start() {
    this.state = "recording";
  }
  stop() {
    this.state = "inactive";
    this.ondataavailable?.({ data: new Blob(["reply-audio"]) });
    this.onstop?.();
  }
}

const clip = { arrayBuffer: async () => new ArrayBuffer(1) } as Blob;

beforeEach(() => {
  jest.useFakeTimers();
  Object.assign(globalThis, {
    RTCPeerConnection: FakePeer,
    AudioContext: FakeAudioContext,
    MediaRecorder: FakeRecorder,
    Audio: class {
      muted = false;
      srcObject = null;
      play = () => Promise.resolve();
    },
  });
  if (!global.crypto?.randomUUID) {
    Object.defineProperty(global, "crypto", {
      configurable: true,
      value: { randomUUID: () => "uuid-1" },
    });
  }
});

afterEach(() => jest.useRealTimers());

const commentary = () =>
  channel.sent.filter((e) => e.type === "session.commentary.append");

it("streams the clip as the call's audio and answers the handoff with the caller's words", async () => {
  const openSession = jest.fn().mockResolvedValue("answer-sdp");
  const answer = jest.fn().mockResolvedValue("Order 456 ships Monday.");
  const streaming: boolean[] = [];
  const done = runVoiceClip({
    clip,
    openSession,
    answer,
    onStreaming: (s) => streaming.push(s),
  });
  await jest.advanceTimersByTimeAsync(0);

  expect(openSession).toHaveBeenCalledWith("offer-sdp");
  expect(peer.tracks).toEqual(["clip-track"]);
  expect(streaming).toEqual([true]);

  channel.emit({ type: "session.input_transcript.delta", delta: "where is " });
  channel.emit({ type: "session.input_transcript.delta", delta: "order 456" });
  channel.emit({
    type: "session.delegation.created",
    delegation: { id: "d1" },
  });
  await jest.advanceTimersByTimeAsync(0);
  expect(answer).toHaveBeenCalledWith("where is order 456");
  expect(commentary()).toEqual([
    expect.objectContaining({
      delegation_id: "d1",
      content: "Order 456 ships Monday.",
    }),
  ]);

  channel.emit({
    type: "session.output_transcript.delta",
    delta: "Order 456 ships Monday.",
  });
  await jest.advanceTimersByTimeAsync(CLIP_MS + REPLY_QUIET_MS + 500);
  const result = await done;

  expect(streaming).toEqual([true, false, false]);
  expect(result.callerText).toBe("where is order 456");
  expect(result.agentText).toBe("Order 456 ships Monday.");
  expect(result.reply.size).toBe("reply-audio".length);
  expect(channel.sent.at(-1)).toEqual({ type: "session.close" });
});

it("keeps the call open while the flow is still answering, even after a quiet filler", async () => {
  let finish: (text: string) => void = () => undefined;
  const answer = jest.fn(
    () =>
      new Promise<string>((resolve) => {
        finish = resolve;
      }),
  );
  let ended = false;
  const done = runVoiceClip({
    clip,
    openSession: jest.fn().mockResolvedValue("answer-sdp"),
    answer,
  }).then((r) => {
    ended = true;
    return r;
  });
  await jest.advanceTimersByTimeAsync(0);
  channel.emit({ type: "session.input_transcript.delta", delta: "order 456?" });
  channel.emit({
    type: "session.delegation.created",
    delegation: { id: "d1" },
  });
  channel.emit({ type: "session.output_transcript.delta", delta: "One sec." });

  // Well past the quiet period: the flow has not answered, so the call stays up.
  await jest.advanceTimersByTimeAsync(CLIP_MS + REPLY_QUIET_MS * 3);
  expect(ended).toBe(false);
  expect(commentary()).toEqual([]);

  finish("It ships Monday.");
  await jest.advanceTimersByTimeAsync(0);
  expect(commentary()).toEqual([
    expect.objectContaining({ content: "It ships Monday." }),
  ]);
  // The quiet period restarts once the answer goes out.
  await jest.advanceTimersByTimeAsync(REPLY_QUIET_MS - 500);
  expect(ended).toBe(false);
  await jest.advanceTimersByTimeAsync(1000);
  await done;
  expect(ended).toBe(true);
});
