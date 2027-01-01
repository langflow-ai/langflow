import { LiveConnection } from "../live-connection";

const closePeer = jest.fn();

class FakePeer {
  iceGatheringState = "complete";
  localDescription = { sdp: "offer" };
  createDataChannel = () => ({ readyState: "connecting" });
  addTrack = jest.fn();
  createOffer = async () => ({});
  setLocalDescription = async () => {};
  setRemoteDescription = async () => {};
  close = closePeer;
}

class FakeAudioContext {
  createAnalyser = () => ({ fftSize: 0, getFloatTimeDomainData: jest.fn() });
  createMediaStreamSource = () => ({ connect: jest.fn() });
  close = async () => {};
}

const open = (exchange: () => Promise<string>, signal: AbortSignal) => {
  const microphone = { getAudioTracks: () => [], getTracks: () => [] };
  const connection = new LiveConnection(microphone as unknown as MediaStream, {
    onEvent: jest.fn(),
    onSpeaking: jest.fn(),
    onLost: jest.fn(),
  });
  return connection.open(exchange, signal);
};
const never = () => new Promise<string>(() => {});

describe("LiveConnection", () => {
  beforeEach(() => {
    jest.useFakeTimers();
    Object.assign(window, {
      RTCPeerConnection: FakePeer,
      AudioContext: FakeAudioContext,
    });
  });

  afterEach(() => jest.useRealTimers());

  it("gives up on a server that never answers the offer", async () => {
    const opening = open(never, new AbortController().signal);
    const failed = expect(opening).rejects.toThrow("did not start");
    await jest.advanceTimersByTimeAsync(20_000);
    await failed;
  });

  it("stops at once when the person ends it", async () => {
    const ending = new AbortController();
    const opening = open(never, ending.signal);
    const failed = expect(opening).rejects.toBeDefined();
    ending.abort();
    await failed;
  });

  it("passes on why the server refused", async () => {
    const refused = async () => {
      throw new Error("no key");
    };
    await expect(open(refused, new AbortController().signal)).rejects.toThrow(
      "no key",
    );
  });
});
