import { create } from "zustand";

/**
 * Recorded clips (on Voice Input nodes) and recorded replies (on Voice Output
 * nodes), keyed by node id, as data URLs so they survive a page reload.
 * shortcut: kept in this browser's localStorage only (a few MB in all), so they do
 * not follow the flow to another browser or user; store them as flow files if
 * they need to.
 */
const STORAGE_KEY = "langflow-voice-clips";

type Recordings = Record<string, string>;

/** Where a recorded-clip run is: streaming the clip, running the flow, recording the reply. */
export type VoiceRunPhase = "idle" | "sending" | "answering" | "replying";

interface VoiceClipStore {
  clips: Recordings;
  replies: Recordings;
  runPhase: VoiceRunPhase;
  setRunPhase: (phase: VoiceRunPhase) => void;
  setClip: (nodeId: string, clip: Blob | null) => Promise<void>;
  setReply: (nodeId: string, reply: Blob | null) => Promise<void>;
}

const load = (): { clips: Recordings; replies: Recordings } => {
  try {
    const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}");
    return { clips: saved.clips ?? {}, replies: saved.replies ?? {} };
  } catch {
    return { clips: {}, replies: {} };
  }
};

const save = (clips: Recordings, replies: Recordings) => {
  try {
    localStorage.setItem(STORAGE_KEY, JSON.stringify({ clips, replies }));
  } catch {
    // Storage full or blocked: the recordings still work until the page reloads.
  }
};

export const blobToDataUrl = (blob: Blob) =>
  new Promise<string>((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(String(reader.result));
    reader.onerror = () => reject(reader.error);
    reader.readAsDataURL(blob);
  });

export const dataUrlToBlob = (url: string): Blob => {
  const [header, data] = url.split(",", 2);
  const type = header.match(/^data:([^;]+)/)?.[1] ?? "audio/webm";
  const bytes = Uint8Array.from(atob(data ?? ""), (c) => c.charCodeAt(0));
  return new Blob([bytes], { type });
};

const withEntry = async (
  entries: Recordings,
  nodeId: string,
  blob: Blob | null,
): Promise<Recordings> => {
  const { [nodeId]: _, ...rest } = entries;
  return blob ? { ...rest, [nodeId]: await blobToDataUrl(blob) } : rest;
};

export const useVoiceClipStore = create<VoiceClipStore>((set, get) => ({
  ...load(),
  runPhase: "idle",
  setRunPhase: (runPhase) => set({ runPhase }),
  setClip: async (nodeId, clip) => {
    const clips = await withEntry(get().clips, nodeId, clip);
    set({ clips });
    save(clips, get().replies);
  },
  setReply: async (nodeId, reply) => {
    const replies = await withEntry(get().replies, nodeId, reply);
    set({ replies });
    save(get().clips, replies);
  },
}));
