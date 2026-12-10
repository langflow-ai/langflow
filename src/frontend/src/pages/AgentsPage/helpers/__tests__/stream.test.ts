import { extractResultText, splitStreamBuffer } from "../stream";

describe("splitStreamBuffer", () => {
  it("parses bare JSON blocks and keeps the unfinished tail", () => {
    const { events, rest } = splitStreamBuffer(
      '{"event":"token","data":{"chunk":"Hi"}}\n\n{"event":"end","da',
    );
    expect(events).toEqual([{ event: "token", data: { chunk: "Hi" } }]);
    expect(rest).toBe('{"event":"end","da');
  });

  it("strips the SSE data prefix", () => {
    const { events } = splitStreamBuffer(
      'data: {"event":"progress","step":"generating"}\n\n',
    );
    expect(events).toEqual([{ event: "progress", step: "generating" }]);
  });

  it("skips malformed blocks without dropping the rest", () => {
    const { events } = splitStreamBuffer('{oops}\n\n{"event":"end"}\n\n');
    expect(events).toEqual([{ event: "end" }]);
  });
});

describe("extractResultText", () => {
  it("reads the first chat message from a RunResponse", () => {
    const result = {
      outputs: [{ outputs: [{ results: { message: { text: "Olá!" } } }] }],
    };
    expect(extractResultText(result)).toBe("Olá!");
  });

  it("returns undefined for unexpected shapes", () => {
    expect(extractResultText(undefined)).toBeUndefined();
    expect(extractResultText({ outputs: [{}] })).toBeUndefined();
  });
});
