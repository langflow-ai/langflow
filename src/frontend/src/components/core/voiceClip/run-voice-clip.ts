import { waitForIce } from "@/components/core/playgroundComponent/chat-view/chat-input/hooks/use-live-voice";

interface LiveEvent {
  type: string;
  delta?: string;
  delegation?: { id: string };
}

export interface VoiceClipCall {
  /** The caller's recorded words, played into the call in place of a microphone. */
  clip: Blob;
  /** Opens the call at the provider from the browser's SDP offer; returns the SDP answer. */
  openSession: (sdp: string) => Promise<string>;
  /** Answers one question the voice model handed over. */
  answer: (question: string) => Promise<string>;
  /** True while the clip is streaming to the provider. */
  onStreaming?: (streaming: boolean) => void;
}

export interface VoiceClipResult {
  /** Everything the voice model said, as one recording. */
  reply: Blob;
  callerText: string;
  agentText: string;
}

// The call ends once the voice model has been quiet this long after its last words
// and every handoff is answered. GPT-Live sends no "turn done" event we rely on.
export const REPLY_QUIET_MS = 3000;
// A call that never quiets down (or never answers) is cut off here.
export const MAX_CALL_MS = 90_000;
const POLL_MS = 250;
// Lets session.close reach GPT-Live before the connection drops.
const CLOSE_GRACE_MS = 500;

/**
 * One voice call driven by a recorded clip instead of a live microphone: the same
 * WebRTC call the wave button opens, so the canvas exercises the real audio path.
 * Each handoff is answered by ``answer`` and everything the model says is recorded.
 */
export async function runVoiceClip({
  clip,
  openSession,
  answer,
  onStreaming,
}: VoiceClipCall): Promise<VoiceClipResult> {
  const pc = new RTCPeerConnection();
  const ctx = new AudioContext();
  try {
    const buffer = await ctx.decodeAudioData(await clip.arrayBuffer());
    // The destination keeps sending silence after the clip ends, which is how the
    // provider hears the caller stop talking.
    const outgoing = ctx.createMediaStreamDestination();
    outgoing.stream
      .getAudioTracks()
      .forEach((track) => pc.addTrack(track, outgoing.stream));

    const chunks: Blob[] = [];
    let recorder: MediaRecorder | null = null;
    // Chrome delivers remote WebRTC audio only to a stream that is attached to a
    // media element; a muted one is enough to make the recorder hear it.
    const sink = new Audio();
    sink.muted = true;
    pc.ontrack = (event) => {
      if (recorder) return;
      sink.srcObject = event.streams[0];
      void sink.play().catch(() => undefined);
      recorder = new MediaRecorder(event.streams[0]);
      recorder.ondataavailable = (e) => {
        if (e.data.size > 0) chunks.push(e.data);
      };
      recorder.start();
    };

    const events = pc.createDataChannel("oai-events");
    const opened = new Promise<void>((resolve, reject) => {
      events.onopen = () => resolve();
      events.onerror = () =>
        reject(new Error("The voice call's event channel failed."));
    });
    const call = {
      caller: "",
      agent: "",
      lastSpokeAt: 0,
      pending: 0,
      clipDone: false,
      closed: false,
    };
    const send = (payload: object) => {
      if (events.readyState === "open") events.send(JSON.stringify(payload));
    };
    const handOff = async (delegationId: string, question: string) => {
      call.pending += 1;
      let content = "Sorry, I didn't catch that. Could you say it again?";
      try {
        if (question)
          content = (await answer(question)) || "The flow returned no answer.";
      } catch {
        content = "The flow failed to answer.";
      } finally {
        call.pending -= 1;
        // The answer is about to be spoken; the quiet period starts over.
        call.lastSpokeAt = Date.now();
      }
      send({
        type: "session.commentary.append",
        event_id: crypto.randomUUID(),
        delegation_id: delegationId,
        content,
      });
    };
    events.onmessage = (message) => {
      const event = JSON.parse(message.data) as LiveEvent;
      switch (event.type) {
        case "session.input_transcript.delta":
          call.caller += event.delta ?? "";
          break;
        case "session.output_transcript.delta":
          call.agent += event.delta ?? "";
          call.lastSpokeAt = Date.now();
          break;
        case "session.delegation.created":
          if (event.delegation) {
            void handOff(event.delegation.id, call.caller.trim());
          }
          break;
        case "session.closed":
          call.closed = true;
          break;
      }
    };

    await pc.setLocalDescription(await pc.createOffer());
    await waitForIce(pc);
    const sdp = await openSession(pc.localDescription?.sdp ?? "");
    await pc.setRemoteDescription({ type: "answer", sdp });
    await opened;

    // Start the clip only once the call is up, so its first words are not lost.
    const source = ctx.createBufferSource();
    source.buffer = buffer;
    source.connect(outgoing);
    onStreaming?.(true);
    await new Promise<void>((resolve) => {
      source.onended = () => resolve();
      source.start();
    });
    call.clipDone = true;
    onStreaming?.(false);

    const startedAt = Date.now();
    await new Promise<void>((resolve) => {
      const timer = setInterval(() => {
        const quiet =
          call.lastSpokeAt > 0 &&
          Date.now() - call.lastSpokeAt >= REPLY_QUIET_MS;
        if (
          call.closed ||
          (call.pending === 0 && quiet) ||
          Date.now() - startedAt >= MAX_CALL_MS
        ) {
          clearInterval(timer);
          resolve();
        }
      }, POLL_MS);
    });

    send({ type: "session.close" });
    const reply = await new Promise<Blob>((resolve) => {
      const done = () =>
        resolve(new Blob(chunks, { type: chunks[0]?.type || "audio/webm" }));
      const active = recorder as MediaRecorder | null;
      if (!active || active.state === "inactive") return done();
      active.onstop = done;
      active.stop();
    });
    sink.srcObject = null;
    return {
      reply,
      callerText: call.caller.trim(),
      agentText: call.agent.trim(),
    };
  } finally {
    onStreaming?.(false);
    setTimeout(() => pc.close(), CLOSE_GRACE_MS);
    void ctx.close();
  }
}
