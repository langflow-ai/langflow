import { dataUrlToBlob } from "../voice-clip-store";

const STORAGE_KEY = "langflow-voice-clips";

it("keeps a recording across a page reload", async () => {
  localStorage.clear();
  const { useVoiceClipStore } = await import("../voice-clip-store");
  await useVoiceClipStore
    .getState()
    .setClip("VoiceInput-1", new Blob(["hi"], { type: "audio/webm" }));

  // A reload builds the store again from storage alone.
  jest.resetModules();
  const reloaded = (await import("../voice-clip-store")).useVoiceClipStore;
  const saved = reloaded.getState().clips["VoiceInput-1"];
  expect(saved).toMatch(/^data:audio\/webm;base64,/);
  expect(dataUrlToBlob(saved).size).toBe(2);
  expect(
    JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}").clips,
  ).toHaveProperty("VoiceInput-1");

  await reloaded.getState().setClip("VoiceInput-1", null);
  jest.resetModules();
  const cleared = (await import("../voice-clip-store")).useVoiceClipStore;
  expect(cleared.getState().clips).toEqual({});
});
