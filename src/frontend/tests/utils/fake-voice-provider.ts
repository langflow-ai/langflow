import type { Page } from "@playwright/test";

export type VoiceCommand = {
  type: string;
  content?: string;
  delegation_id?: string | null;
  item?: { type: string; call_id?: string; output?: string };
};

type FakeProvider = {
  answer: (offer: string) => Promise<string>;
  send: (event: unknown) => void;
  hangUp: () => void;
  received: VoiceCommand[];
};

type FakeWindow = Window & {
  voiceProvider: FakeProvider;
  sayToBrowser: (transcript: string) => void;
  isListening: () => boolean;
};

/**
 * Stands in for the voice provider: a second WebRTC peer in the page answers the real
 * offer, so the whole client path runs over a real data channel and no session is billed.
 */
export async function mockVoiceProvider(
  page: Page,
  /** A model the voice provider does not run, so the page asks the server for each step. */
  actionModel: { provider: string; name: string } | null = null,
) {
  const sessions: { history: { role: string; text: string }[] }[] = [];

  await page.addInitScript(() => {
    const fake = window as unknown as FakeWindow;
    let channel: RTCDataChannel | undefined;
    let peer: RTCPeerConnection | undefined;
    fake.voiceProvider = {
      received: [],
      send: (event) => channel?.send(JSON.stringify(event)),
      hangUp: () => peer?.close(),
      answer: async (offer) => {
        const answering = new RTCPeerConnection();
        peer = answering;
        answering.ondatachannel = (event) => {
          channel = event.channel;
          channel.onmessage = ({ data }) => {
            const command = JSON.parse(data);
            fake.voiceProvider.received.push(command);
            if (command.type === "session.close") {
              fake.voiceProvider.send({
                type: "session.closed",
                reason: "close_requested",
              });
            }
          };
          const start = () =>
            fake.voiceProvider.send({ type: "session.started" });
          if (channel.readyState === "open") start();
          else channel.onopen = start;
        };
        const speech = new AudioContext()
          .createMediaStreamDestination()
          .stream.getAudioTracks()[0];
        answering.addTrack(speech);
        await answering.setRemoteDescription({ type: "offer", sdp: offer });
        await answering.setLocalDescription(await answering.createAnswer());
        await new Promise<void>((resolve) => {
          if (answering.iceGatheringState === "complete") resolve();
          answering.onicegatheringstatechange = () => {
            if (answering.iceGatheringState === "complete") resolve();
          };
        });
        return answering.localDescription?.sdp ?? "";
      },
    };

    // Headless browsers open no audio device, so the microphone is a silent generated track.
    navigator.mediaDevices.getUserMedia = async () =>
      new AudioContext().createMediaStreamDestination().stream;

    // Headless browsers have no speech service, so the test speaks to the wake listener directly.
    class FakeRecognition extends EventTarget {
      static live: FakeRecognition | undefined;
      onresult: ((event: unknown) => void) | null = null;
      onend: (() => void) | null = null;
      start() {
        FakeRecognition.live = this;
      }
      stop() {
        this.abort();
      }
      abort() {
        if (FakeRecognition.live === this) FakeRecognition.live = undefined;
        this.onend?.();
      }
    }
    Object.assign(window, {
      SpeechRecognition: FakeRecognition,
      webkitSpeechRecognition: FakeRecognition,
    });
    fake.isListening = () => !!FakeRecognition.live?.onresult;
    fake.sayToBrowser = (transcript) =>
      FakeRecognition.live?.onresult?.({
        resultIndex: 0,
        results: [[{ transcript }]],
      });
  });

  await page.route("**/api/v1/voice-control/sessions", async (route) => {
    const body = route.request().postDataJSON();
    sessions.push(body);
    try {
      const sdp = await page.evaluate(
        (offer) =>
          (window as unknown as FakeWindow).voiceProvider.answer(offer),
        body.sdp as string,
      );
      await route.fulfill({
        status: 201,
        json: { session_id: "test", sdp, action_model: actionModel },
      });
    } catch {
      // The person ended the call, or the test ended, before the answer.
    }
  });

  const send = (event: unknown) =>
    page.evaluate(
      (sent) => (window as unknown as FakeWindow).voiceProvider.send(sent),
      event,
    );
  const received = (): Promise<VoiceCommand[]> =>
    page.evaluate(
      () => (window as unknown as FakeWindow).voiceProvider.received,
    );
  let calls = 0;

  return {
    sessions,
    send,
    received,
    hangUp: () =>
      page.evaluate(() =>
        (window as unknown as FakeWindow).voiceProvider.hangUp(),
      ),
    hears: (delta: string) =>
      send({ type: "session.input_transcript.delta", delta }),
    says: (delta: string) =>
      send({ type: "session.output_transcript.delta", delta }),
    listening: () =>
      page.waitForFunction(() =>
        (window as unknown as FakeWindow).isListening(),
      ),
    sayToBrowser: (transcript: string) =>
      page.evaluate(
        (text) => (window as unknown as FakeWindow).sayToBrowser(text),
        transcript,
      ),
    /** Asks for tools as one backend response, and returns the results by call. */
    callTools: async (
      tools: { name: string; args?: Record<string, unknown> }[],
      { delegation = "d1", timeout = 20_000 } = {},
    ): Promise<Record<string, unknown>[]> => {
      const event = (nested: unknown) =>
        send({
          type: "response.event",
          delegation_id: delegation,
          event: nested,
        });
      await event({ type: "response.created", response: { id: "r" } });
      const ids: string[] = [];
      for (const { name, args = {} } of tools) {
        calls += 1;
        ids.push(`call_${calls}`);
        await event({
          type: "response.output_item.done",
          item: {
            type: "function_call",
            call_id: `call_${calls}`,
            name,
            arguments: JSON.stringify(args),
          },
        });
      }
      await event({ type: "response.completed", response: { id: "r" } });
      await page.waitForFunction(
        (expected) => {
          const { received } = (window as unknown as FakeWindow).voiceProvider;
          const answered = received.map((command) => command.item?.call_id);
          return expected.every((id) => answered.includes(id));
        },
        ids,
        { timeout },
      );
      const commands = await received();
      return ids.map((id) =>
        JSON.parse(
          commands.find((command) => command.item?.call_id === id)?.item
            ?.output ?? "{}",
        ),
      );
    },
    /** Ends the backend's turn with no more calls. */
    finish: async (delegation = "d1") => {
      for (const type of ["response.created", "response.completed"]) {
        await send({
          type: "response.event",
          delegation_id: delegation,
          event: { type, response: { id: "last" } },
        });
      }
    },
  };
}
