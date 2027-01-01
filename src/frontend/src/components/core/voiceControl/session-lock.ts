const LOCK = "langflow-voice-session";

/**
 * Keeps one billed conversation per browser. A click takes over from another
 * window; the wake phrase does not, because both windows heard it.
 * Resolves to the release function, or to null when another window is talking.
 */
export function takeSession(
  takeOver: boolean,
  onTaken: () => void,
): Promise<(() => void) | null> {
  const { locks } = navigator;
  if (!locks) return Promise.resolve(() => {});
  return new Promise((resolve) => {
    let release = () => {};
    const held = new Promise<void>((done) => {
      release = done;
    });
    locks
      .request(
        LOCK,
        takeOver ? { steal: true } : { ifAvailable: true },
        (lock) => {
          resolve(lock ? release : null);
          return lock ? held : undefined;
        },
      )
      .catch(() => {
        resolve(null);
        onTaken();
      });
  });
}
