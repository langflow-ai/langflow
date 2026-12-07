import { act, renderHook, waitFor } from "@testing-library/react";
import { useLiveVoice } from "../use-live-voice";

const mockPost = jest.fn();
jest.mock("@/controllers/API/api", () => ({
  api: { post: (...args: unknown[]) => mockPost(...args) },
}));
jest.mock("@/controllers/API/helpers/constants", () => ({
  getURL: () => "/api/v1/voice",
}));
const mockInvalidate = jest.fn();
jest.mock("@/contexts", () => ({
  queryClient: { invalidateQueries: (...a: unknown[]) => mockInvalidate(...a) },
}));

class FakeChannel {
  readyState = "open";
  sent: Record<string, unknown>[] = [];
  onmessage: ((m: { data: string }) => void) | null = null;
  send(data: string) {
    this.sent.push(JSON.parse(data));
  }
  emit(event: object) {
    this.onmessage?.({ data: JSON.stringify(event) });
  }
}

let channel: FakeChannel;
const micTrack = { stop: jest.fn(), enabled: true };

class FakePeer {
  iceGatheringState = "complete";
  localDescription = { sdp: "offer-sdp" };
  remote: unknown = null;
  ontrack = null;
  onicegatheringstatechange = null;
  close = jest.fn();
  private tracks: (typeof micTrack)[] = [];
  addTrack(track: typeof micTrack) {
    this.tracks.push(track);
  }
  getSenders() {
    return this.tracks.map((track) => ({ track }));
  }
  createDataChannel() {
    channel = new FakeChannel();
    return channel;
  }
  async createOffer() {
    return { type: "offer", sdp: "offer-sdp" };
  }
  async setLocalDescription() {}
  async setRemoteDescription(desc: unknown) {
    this.remote = desc;
  }
}

beforeEach(() => {
  jest.useRealTimers();
  mockPost.mockReset();
  mockPost.mockResolvedValue({ data: {} });
  mockInvalidate.mockReset();
  micTrack.stop.mockReset();
  micTrack.enabled = true;
  Object.assign(globalThis, {
    RTCPeerConnection: FakePeer,
    Audio: class {
      autoplay = false;
      srcObject = null;
    },
  });
  Object.defineProperty(global.navigator, "mediaDevices", {
    configurable: true,
    value: {
      getUserMedia: jest
        .fn()
        .mockResolvedValue({ getTracks: () => [micTrack] }),
    },
  });
  if (!global.crypto?.randomUUID) {
    Object.defineProperty(global, "crypto", {
      configurable: true,
      value: { randomUUID: () => "uuid-1" },
    });
  }
});

const startCall = async (onError = jest.fn()) => {
  mockPost.mockResolvedValueOnce({
    data: { session: { id: "live_1" }, transport: { sdp: "answer-sdp" } },
  });
  const hook = renderHook(() =>
    useLiveVoice({ flowId: "flow-1", sessionId: "chat-1", onError }),
  );
  await act(async () => {
    await hook.result.current.start();
  });
  return hook;
};

describe("useLiveVoice", () => {
  it("signs the session through the backend and starts listening", async () => {
    const { result } = await startCall();

    expect(mockPost).toHaveBeenCalledWith("/api/v1/voice/live/flow-1/session", {
      sdp: "offer-sdp",
      session_id: "chat-1",
      server_control: true,
    });
    expect(result.current.state).toBe("listening");
  });

  it("sends only the current turn to the flow and speaks its answer", async () => {
    const { result } = await startCall();
    mockPost.mockImplementation(async (url: string) => ({
      data: url.endsWith("/delegate") ? { text: "Ships Dec 9" } : {},
    }));

    act(() => {
      channel.emit({ type: "session.input_transcript.delta", delta: "hi" });
      channel.emit({
        type: "session.output_transcript.delta",
        delta: "Hello!",
      });
      channel.emit({
        type: "session.input_transcript.delta",
        delta: "where is order 456",
      });
      channel.emit({
        type: "session.delegation.created",
        delegation: { id: "del_1" },
      });
    });

    await waitFor(() =>
      expect(channel.sent).toContainEqual(
        expect.objectContaining({
          type: "session.commentary.append",
          delegation_id: "del_1",
          content: "Ships Dec 9",
        }),
      ),
    );
    expect(mockPost).toHaveBeenCalledWith(
      "/api/v1/voice/live/flow-1/delegate",
      { text: "where is order 456", session_id: "chat-1" },
    );
    expect(mockInvalidate).toHaveBeenCalled();
    expect(result.current.caption).toBe("where is order 456");
  });

  it("does not run the flow on an empty turn", async () => {
    await startCall();

    act(() => {
      channel.emit({
        type: "session.delegation.created",
        delegation: { id: "del_2" },
      });
    });

    await waitFor(() => expect(channel.sent).toHaveLength(1));
    expect(mockPost).toHaveBeenCalledTimes(1); // only the session call
  });

  it("mute stops sending the caller's audio and unmute resumes it", async () => {
    const { result } = await startCall();

    act(() => result.current.toggleMute());
    expect(result.current.muted).toBe(true);
    expect(micTrack.enabled).toBe(false);

    act(() => result.current.toggleMute());
    expect(result.current.muted).toBe(false);
    expect(micTrack.enabled).toBe(true);
  });

  it("reports how loud the call is and drops to silence once it ends", async () => {
    // A square wave at a quarter of full scale: RMS 0.25, which reads as full level.
    let amplitude = 32;
    const close = jest.fn().mockResolvedValue(undefined);
    Object.assign(globalThis, {
      AudioContext: class {
        createAnalyser() {
          return {
            fftSize: 0,
            getByteTimeDomainData(samples: Uint8Array) {
              samples.forEach((_, i) => {
                samples[i] = 128 + (i % 2 ? amplitude : -amplitude);
              });
            },
          };
        }
        createMediaStreamSource() {
          return { connect: jest.fn() };
        }
        close = close;
      },
    });
    const { result } = await startCall();
    expect(result.current.getLevel()).toBeCloseTo(1);

    amplitude = 0;
    expect(result.current.getLevel()).toBe(0);

    amplitude = 32;
    act(() => result.current.stop());
    expect(close).toHaveBeenCalled();
    expect(result.current.getLevel()).toBe(0);
    delete (globalThis as { AudioContext?: unknown }).AudioContext;
  });

  it("tags the caption with who is speaking", async () => {
    const { result } = await startCall();

    act(() =>
      channel.emit({ type: "session.input_transcript.delta", delta: "hi" }),
    );
    expect(result.current.caption).toBe("hi");
    expect(result.current.captionSpeaker).toBe("caller");

    act(() =>
      channel.emit({
        type: "session.output_transcript.delta",
        delta: "Hello!",
      }),
    );
    expect(result.current.caption).toBe("Hello!");
    expect(result.current.captionSpeaker).toBe("agent");
  });

  it("stop closes the session and releases the microphone", async () => {
    const { result } = await startCall();

    act(() => result.current.stop());

    expect(channel.sent).toContainEqual({ type: "session.close" });
    expect(micTrack.stop).toHaveBeenCalled();
    expect(result.current.state).toBe("idle");
  });

  it("reports a backend refusal and returns to idle", async () => {
    const onError = jest.fn();
    mockPost.mockRejectedValueOnce({
      response: { data: { detail: { message: "OpenAI API key not found." } } },
    });
    const { result } = renderHook(() =>
      useLiveVoice({ flowId: "flow-1", sessionId: null, onError }),
    );

    await act(async () => {
      await result.current.start();
    });

    expect(onError).toHaveBeenCalledWith("OpenAI API key not found.");
    expect(result.current.state).toBe("idle");
    expect(micTrack.stop).toHaveBeenCalled();
  });
});

describe("useLiveVoice transcript", () => {
  const transcriptCalls = () =>
    mockPost.mock.calls.filter(([url]) => String(url).endsWith("/transcript"));

  it("saves a small-talk turn once the next turn starts", async () => {
    await startCall();

    act(() => {
      channel.emit({ type: "session.input_transcript.delta", delta: "hi" });
      channel.emit({
        type: "session.output_transcript.delta",
        delta: "Hello!",
      });
      channel.emit({ type: "session.input_transcript.delta", delta: "thanks" });
    });

    expect(transcriptCalls()).toEqual([
      [
        "/api/v1/voice/live/flow-1/transcript",
        { session_id: "chat-1", user_text: "hi", agent_text: "Hello!" },
      ],
    ]);
  });

  it("does not save a turn the flow answered", async () => {
    await startCall();

    act(() => {
      channel.emit({
        type: "session.input_transcript.delta",
        delta: "order 456?",
      });
      channel.emit({
        type: "session.delegation.created",
        delegation: { id: "del_3" },
      });
      channel.emit({
        type: "session.output_transcript.delta",
        delta: "Dec 9.",
      });
      channel.emit({ type: "session.input_transcript.delta", delta: "ok" });
    });

    expect(transcriptCalls()).toEqual([]);
  });

  it("saves the last unsaved turn when the call ends", async () => {
    const { result } = await startCall();

    act(() => {
      channel.emit({ type: "session.input_transcript.delta", delta: "bye" });
      channel.emit({
        type: "session.output_transcript.delta",
        delta: "Goodbye!",
      });
    });
    act(() => result.current.stop());

    expect(transcriptCalls()).toEqual([
      [
        "/api/v1/voice/live/flow-1/transcript",
        { session_id: "chat-1", user_text: "bye", agent_text: "Goodbye!" },
      ],
    ]);
  });
});

describe("useLiveVoice with server control", () => {
  it("leaves handoffs and saving to the server and only shows progress", async () => {
    mockPost.mockResolvedValueOnce({
      data: {
        session: { id: "live_1" },
        transport: { sdp: "answer-sdp" },
        server_control: true,
      },
    });
    const { result } = renderHook(() =>
      useLiveVoice({
        flowId: "flow-1",
        sessionId: "chat-1",
        onError: jest.fn(),
      }),
    );
    await act(async () => {
      await result.current.start();
    });

    act(() => {
      channel.emit({ type: "session.input_transcript.delta", delta: "hi" });
      channel.emit({ type: "session.output_transcript.delta", delta: "Hey!" });
      channel.emit({ type: "session.input_transcript.delta", delta: "order?" });
      channel.emit({
        type: "session.delegation.created",
        delegation: { id: "del_1" },
      });
    });

    expect(result.current.state).toBe("thinking");
    expect(mockPost).toHaveBeenCalledTimes(1); // the session call only
    expect(channel.sent).toEqual([]);
    expect(mockInvalidate).toHaveBeenCalled();
  });
});
