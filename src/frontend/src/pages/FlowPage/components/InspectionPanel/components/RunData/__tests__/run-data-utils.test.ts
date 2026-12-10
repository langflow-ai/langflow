import type { ComponentRunRecord } from "@/controllers/API/queries/run-inspection";
import type { APITemplateType, OutputFieldType } from "@/types/api";
import {
  annotationsUnder,
  fieldsNotRecorded,
  formatRunTime,
  outputsNotProduced,
  parseJsonFields,
  parseJsonText,
  recordRefetchInterval,
  shortComponentId,
} from "../run-data-utils";

const notFound = { state: "run_not_found" } as ComponentRunRecord;
const recorded = { state: "recorded" } as ComponentRunRecord;

describe("recordRefetchInterval", () => {
  it("backs off while the record is missing inside the window", () => {
    expect(recordRefetchInterval(notFound, 1, 10_000, 0)).toBe(500);
    expect(recordRefetchInterval(notFound, 2, 10_000, 0)).toBe(1000);
    expect(recordRefetchInterval(notFound, 6, 10_000, 0)).toBe(2000);
  });

  it("stops after the window, without a window, or once recorded", () => {
    expect(recordRefetchInterval(notFound, 1, 10_000, 10_000)).toBe(false);
    expect(recordRefetchInterval(notFound, 1, null, 0)).toBe(false);
    expect(recordRefetchInterval(recorded, 1, 10_000, 0)).toBe(false);
    expect(recordRefetchInterval(undefined, 0, 10_000, 0)).toBe(false);
  });
});

describe("shortComponentId", () => {
  it("keeps the random suffix of a vertex ID", () => {
    expect(shortComponentId("ChatInput-ab12c")).toBe("ab12c");
    expect(shortComponentId("plain")).toBe("plain");
    expect(shortComponentId("trailing-")).toBe("trailing-");
  });
});

describe("formatRunTime", () => {
  const now = new Date("2026-12-09T15:00:00Z");

  it("shows the time alone for today and the date too for other days", () => {
    const today = formatRunTime("2026-12-09T14:30:05Z", "en-US", now);
    const earlier = formatRunTime("2026-11-02T14:30:05Z", "en-US", now);

    expect(today).not.toMatch(/2026/);
    expect(earlier).toMatch(/2026/);
  });

  it("returns null for a missing or invalid time", () => {
    expect(formatRunTime(null, "en-US", now)).toBeNull();
    expect(formatRunTime("not a time", "en-US", now)).toBeNull();
  });
});

describe("fieldsNotRecorded", () => {
  it("lists node fields the record has no value for", () => {
    const template = {
      _type: "Component",
      code: { display_name: "Code" },
      input_value: { display_name: "Input" },
      api_key: { display_name: "API Key" },
      added_later: { display_name: "" },
    } as unknown as APITemplateType;

    expect(fieldsNotRecorded(template, { input_value: "hi" })).toEqual([
      { name: "api_key", displayName: "API Key" },
      { name: "added_later", displayName: "added_later" },
    ]);
  });

  it("treats a missing record as recording nothing", () => {
    const template = {
      input_value: { display_name: "Input" },
    } as unknown as APITemplateType;

    expect(fieldsNotRecorded(template, null)).toEqual([
      { name: "input_value", displayName: "Input" },
    ]);
  });
});

describe("outputsNotProduced", () => {
  it("lists declared outputs missing from the record", () => {
    const outputs = [
      { name: "message", display_name: "Message" },
      { name: "data", display_name: "" },
    ] as OutputFieldType[];

    expect(outputsNotProduced(outputs, { message: { text: "hi" } })).toEqual([
      { name: "data", displayName: "data" },
    ]);
  });
});

describe("annotationsUnder", () => {
  it("keeps annotations at and below a path, relative to it", () => {
    const annotations = [
      { path: ["message", "text"], kind: "truncated" as const },
      { path: ["message"], kind: "unserializable" as const },
      { path: ["data"], kind: "redacted" as const },
    ];

    expect(annotationsUnder(annotations, ["message"])).toEqual([
      { path: ["text"], kind: "truncated" },
      { path: [], kind: "unserializable" },
    ]);
  });
});

describe("parseJsonText", () => {
  it("parses objects and arrays only", () => {
    expect(parseJsonText('{"a": 1}')).toEqual({ a: 1 });
    expect(parseJsonText(" [1, 2] ")).toEqual([1, 2]);
    expect(parseJsonText("42")).toBeUndefined();
    expect(parseJsonText('"text"')).toBeUndefined();
    expect(parseJsonText("{not json")).toBeUndefined();
    expect(parseJsonText({ a: 1 })).toBeUndefined();
  });
});

describe("parseJsonFields", () => {
  it("shows top-level JSON text as a tree and leaves annotated fields alone", () => {
    const value = {
      event_payload: '{"id": 7}',
      shortened: '{"id": 7, "na',
      masked: '{"secret": 1}',
      plain: "hello",
    };
    const result = parseJsonFields(value, [
      { path: ["masked"], kind: "redacted" },
    ]);

    expect(result.parsed).toEqual(["event_payload"]);
    expect(result.value).toEqual({
      event_payload: { id: 7 },
      shortened: '{"id": 7, "na',
      masked: '{"secret": 1}',
      plain: "hello",
    });
  });

  it("returns the value unchanged when nothing parses", () => {
    const value = { plain: "hello" };
    const result = parseJsonFields(value, []);

    expect(result.value).toBe(value);
    expect(result.parsed).toEqual([]);
    expect(result.annotations).toEqual([]);
  });

  it("turns mask text inside parsed JSON into redacted notes", () => {
    const given = [{ path: ["masked"], kind: "redacted" as const }];
    const result = parseJsonFields(
      {
        event_payload:
          '{"token": "[REDACTED]", "items": ["**********", "ok"], "note": "*****x"}',
        masked: null,
      },
      given,
    );

    expect(result.value).toEqual({
      event_payload: { token: null, items: [null, "ok"], note: "*****x" },
      masked: null,
    });
    expect(result.annotations).toEqual([
      ...given,
      { path: ["event_payload", "token"], kind: "redacted" },
      { path: ["event_payload", "items", 0], kind: "redacted" },
    ]);
  });
});
