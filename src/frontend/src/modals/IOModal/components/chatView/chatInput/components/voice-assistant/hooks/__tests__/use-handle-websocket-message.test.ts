import { useHandleWebsocketMessage } from "../use-handle-websocket-message";

function receiveError(payload: object) {
  const setStatus = jest.fn();
  const setIsBuilding = jest.fn();
  const showPlaybackError = jest.fn();
  const showKeyError = jest.fn();
  const interrupt = jest.fn();

  useHandleWebsocketMessage(
    new MessageEvent("message", {
      data: JSON.stringify({ type: "error", ...payload }),
    }),
    interrupt,
    { current: null },
    { current: [] },
    { current: false },
    jest.fn(),
    setIsBuilding,
    jest.fn(),
    jest.fn(),
    jest.fn(),
    [],
    setStatus,
    {},
    jest.fn(),
    jest.fn(),
    jest.fn(),
    jest.fn(),
    showPlaybackError,
    showKeyError,
  );

  return {
    setStatus,
    setIsBuilding,
    showPlaybackError,
    showKeyError,
    interrupt,
  };
}

describe("voice WebSocket errors", () => {
  it("shows a speech failure without changing the build or reporting a key error", () => {
    const message = "OpenAI speech generation failed.";
    const { showPlaybackError, showKeyError, setIsBuilding } = receiveError({
      code: "speech_generation_failed",
      error: { message },
    });

    expect(showPlaybackError).toHaveBeenCalledWith(message);
    expect(showKeyError).not.toHaveBeenCalled();
    expect(setIsBuilding).not.toHaveBeenCalled();
  });

  it("keeps the API key alert separate from playback", () => {
    const { showKeyError, showPlaybackError } = receiveError({
      error: { message: "Invalid API key" },
    });
    expect(showKeyError).toHaveBeenCalledTimes(1);
    expect(showPlaybackError).not.toHaveBeenCalled();
  });

  it("interrupts playback when there is no active response", () => {
    const { interrupt, showPlaybackError } = receiveError({
      error: { message: "Cancellation failed: no active response found" },
    });
    expect(interrupt).toHaveBeenCalledTimes(1);
    expect(showPlaybackError).not.toHaveBeenCalled();
  });

  it.each([{ message: "Connection lost" }, "Connection lost"])(
    "uses the readable message for %j",
    (error) => {
      expect(receiveError({ error }).setStatus).toHaveBeenCalledWith(
        "Error: Connection lost",
      );
    },
  );

  it.each([null, {}, { message: 123 }])(
    "handles malformed errors like %j",
    (error) => {
      const { showPlaybackError, setStatus } = receiveError({ error });
      expect(showPlaybackError).not.toHaveBeenCalled();
      expect(setStatus).toHaveBeenCalledWith("Error: Connection error");
    },
  );
});
