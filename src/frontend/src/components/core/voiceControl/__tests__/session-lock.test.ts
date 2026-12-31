import { takeSession } from "../session-lock";

type Options = { steal?: boolean; ifAvailable?: boolean };
type Grant = (lock: object | null) => Promise<void> | undefined;

/** The part of the Web Locks API the module uses, which jsdom lacks. */
function fakeLocks() {
  let evict: ((reason: Error) => void) | null = null;
  return {
    request: (_name: string, options: Options, grant: Grant) =>
      new Promise<void>((resolve, reject) => {
        if (evict && options.ifAvailable) {
          void grant(null);
          resolve();
          return;
        }
        evict?.(new Error("AbortError"));
        evict = reject;
        void grant({})?.then(() => {
          if (evict === reject) evict = null;
          resolve();
        });
      }),
  };
}

const flush = () => new Promise((resolve) => setTimeout(resolve, 0));

describe("takeSession", () => {
  beforeEach(() =>
    Object.defineProperty(navigator, "locks", {
      configurable: true,
      value: fakeLocks(),
    }),
  );
  afterEach(() => Reflect.deleteProperty(navigator, "locks"));

  it("does not wake a second window while one is talking", async () => {
    const onTaken = jest.fn();
    const release = await takeSession(true, onTaken);
    expect(await takeSession(false, jest.fn())).toBeNull();
    expect(onTaken).not.toHaveBeenCalled();

    release?.();
    await flush();
    expect(await takeSession(false, jest.fn())).not.toBeNull();
  });

  it("ends the other window's conversation when the person clicks here", async () => {
    const onTaken = jest.fn();
    await takeSession(true, onTaken);
    expect(await takeSession(true, jest.fn())).not.toBeNull();
    await flush();
    expect(onTaken).toHaveBeenCalledTimes(1);
  });
});
