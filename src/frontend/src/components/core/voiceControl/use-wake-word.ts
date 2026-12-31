import { type RefObject, useEffect, useState } from "react";
import { getLocalStorage, setLocalStorage } from "@/utils/local-storage-util";
import { canListenForWake, WakeListener } from "./wake-listener";

const LOCK = "langflow-voice-wake";
const ASKED_KEY = "langflow-voice-microphone-asked";

/** Asks for the microphone once, so the wake phrase works before any click. */
async function mayListen(): Promise<boolean> {
  try {
    const { state } = await navigator.permissions.query({
      name: "microphone" as PermissionName,
    });
    if (state !== "prompt") return state === "granted";
    if (getLocalStorage(ASKED_KEY) === "true") return false;
    setLocalStorage(ASKED_KEY, "true");
    const microphone = await navigator.mediaDevices.getUserMedia({
      audio: true,
    });
    for (const track of microphone.getTracks()) track.stop();
    return true;
  } catch {
    return false;
  }
}

/** One window at a time listens, so two windows side by side do not both wake. */
function useOnlyListener(enabled: boolean): boolean {
  const [visible, setVisible] = useState(
    () => document.visibilityState === "visible",
  );
  const [chosen, setChosen] = useState(false);

  useEffect(() => {
    const update = () => setVisible(document.visibilityState === "visible");
    document.addEventListener("visibilitychange", update);
    return () => document.removeEventListener("visibilitychange", update);
  }, []);

  useEffect(() => {
    if (!enabled || !visible || !canListenForWake() || !navigator.locks) return;
    const leaving = new AbortController();
    const left = new Promise<void>((resolve) =>
      leaving.signal.addEventListener("abort", () => resolve()),
    );
    navigator.locks
      .request(LOCK, { signal: leaving.signal }, () => {
        setChosen(true);
        return left;
      })
      .catch(() => {});
    return () => {
      setChosen(false);
      leaving.abort();
    };
  }, [enabled, visible]);

  return chosen;
}

/** Wakes the assistant on "hey assistant" while it sleeps in the window the person has in view. */
export function useWakeWord(
  enabled: boolean,
  asleep: boolean,
  listener: RefObject<WakeListener | null>,
  onWake: () => void,
): void {
  const chosen = useOnlyListener(enabled);

  useEffect(() => {
    if (!asleep || !chosen) return;
    let left = false;
    const next = new WakeListener(onWake);
    void mayListen().then((allowed) => {
      if (left || !allowed) return;
      listener.current = next;
      void next.start();
    });
    return () => {
      left = true;
      // After the wake phrase it stays on until the session takes the command over.
      if (!next.woke) next.stop();
    };
  }, [asleep, chosen, listener, onWake]);
}
