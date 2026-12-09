import type { EdgeType } from "@/types/flow";
import {
  canFallBackToSavedValue,
  canMapConnection,
  checkMappingAgainstSample,
  chooseTargetKind,
  convertMappedValue,
  createFieldMapping,
  type FieldMappingTargetKind,
  type FieldPath,
  formatFieldPath,
  getEdgeFieldMapping,
  getLatestOutputSample,
  getMappableSourceOutput,
  getMappingTargetKinds,
  getMappingTargetProblem,
  IncompatibleValueError,
  isSameFieldMapping,
  isStructuredOutputTypes,
  lookupFieldPath,
  MAX_FIELD_PATH_SEGMENTS,
  normalizeSampleValue,
  parseFieldPath,
  previewConversion,
  readFieldMapping,
  shortenFieldPath,
  withFieldMapping,
} from "../field-mapping";
import {
  flowPoolWith,
  mappedEdge,
  SAMPLE_EVENT,
  SOURCE_HANDLE,
  SOURCE_ID,
  sourceNode,
  targetHandleFor,
  targetNode,
} from "./field-mapping-fixtures";

// These tables mirror the engine's tests in
// src/lfx/tests/unit/graph/edge/test_field_mapping.py. Keep them in step.

describe("paths", () => {
  it.each([
    [["payload", "data", "from"], "payload.data.from"],
    [["payload", "items", 0, "id"], "payload.items[0].id"],
    [["items", -1], "items[-1]"],
    [["payload", "first name"], 'payload["first name"]'],
    [["headers", "x-id"], 'headers["x-id"]'],
    [["a.b"], '["a.b"]'],
    [["0"], '["0"]'],
    [[0], "[0]"],
    [["$ref", "_x1"], "$ref._x1"],
    [["", "café"], '[""]["café"]'],
  ] as [FieldPath, string][])(
    "formats %j as %s and reads it back",
    (path, display) => {
      expect(formatFieldPath(path)).toBe(display);
      expect(parseFieldPath(display)).toEqual({ ok: true, path });
    },
  );

  it("trims the typed path and reads escaped quotes in a key", () => {
    expect(parseFieldPath('  payload["say \\"hi\\""]  ')).toEqual({
      ok: true,
      path: ["payload", 'say "hi"'],
    });
  });

  it.each([
    ["", "empty"],
    ["   ", "empty"],
    ["payload..from", "syntax"],
    [".payload", "syntax"],
    ["payload.", "syntax"],
    ["items[0", "syntax"],
    ["items[x]", "syntax"],
    ["items[1.5]", "syntax"],
    ["items['x']", "syntax"],
    ['items["x]', "syntax"],
    ["payload data", "syntax"],
    ["items.0", "index"],
    ["0", "index"],
    [
      Array(MAX_FIELD_PATH_SEGMENTS + 1)
        .fill("a")
        .join("."),
      "tooLong",
    ],
  ])("refuses %j with %s", (text, error) => {
    expect(parseFieldPath(text)).toEqual({ ok: false, error });
  });

  it("accepts the longest allowed path", () => {
    const text = Array(MAX_FIELD_PATH_SEGMENTS).fill("a").join(".");
    expect(parseFieldPath(text)).toMatchObject({ ok: true });
  });

  it("shortens a long path to its last two segments", () => {
    expect(shortenFieldPath(["payload", "data", "from"])).toBe(
      "payload.data.from",
    );
    expect(
      shortenFieldPath(["payload", "deeply", "nested", "items", 0, "phone"]),
    ).toBe("…[0].phone");
    expect(shortenFieldPath(["a_very_long_key_name", "another_long_key"])).toBe(
      "a_very_long_key_name.another_long_key",
    );
  });
});

describe("the stored mapping", () => {
  it("reads the stored shape and fills the defaults", () => {
    expect(
      readFieldMapping({
        version: 1,
        path: ["payload", "items", -1, "id"],
        onMissing: "default",
      }),
    ).toEqual({
      version: 1,
      path: ["payload", "items", -1, "id"],
      onMissing: "default",
    });
    expect(readFieldMapping({ path: ["a"] })).toEqual({
      version: 1,
      path: ["a"],
      onMissing: "error",
    });
  });

  it.each([
    ["text", "payload.data"],
    ["no path", {}],
    ["an empty path", { path: [] }],
    ["a text path", { path: "payload.data" }],
    ["a path that is too long", { path: Array(33).fill("a") }],
    ["a boolean segment", { path: ["a", true] }],
    ["a fractional segment", { path: ["a", 1.5] }],
    ["a null segment", { path: ["a", null] }],
    ["an unknown onMissing", { path: ["a"], onMissing: "skip" }],
    ["a newer version", { path: ["a"], version: 2 }],
    ["version 0", { path: ["a"], version: 0 }],
    ["a text version", { path: ["a"], version: "1" }],
    ["null", null],
  ])("ignores a mapping with %s", (_label, raw) => {
    expect(readFieldMapping(raw)).toBeNull();
  });

  it("creates version 1 mappings that copy the path", () => {
    const path = ["payload", "data"];
    const mapping = createFieldMapping(path);
    path.push("changed");

    expect(mapping).toEqual({
      version: 1,
      path: ["payload", "data"],
      onMissing: "error",
    });
  });

  it("compares mappings by value", () => {
    expect(
      isSameFieldMapping(
        { version: 1, path: ["a", 0] },
        { version: 1, path: ["a", 0], onMissing: "error" },
      ),
    ).toBe(true);
    expect(
      isSameFieldMapping(
        { version: 1, path: ["a", 0] },
        { version: 1, path: ["a", "0"] },
      ),
    ).toBe(false);
    expect(isSameFieldMapping(undefined, null)).toBe(true);
    expect(isSameFieldMapping({ version: 1, path: ["a"] }, undefined)).toBe(
      false,
    );
  });

  it("sets and removes a mapping without touching the handles or id", () => {
    const edge = mappedEdge("to_number", null);
    const mapping = createFieldMapping(["payload", "data", "from"]);

    const mapped = withFieldMapping(edge, mapping);
    expect(mapped.id).toBe(edge.id);
    expect(mapped.sourceHandle).toBe(edge.sourceHandle);
    expect(mapped.targetHandle).toBe(edge.targetHandle);
    expect(mapped.data?.fieldMapping).toEqual(mapping);
    expect(getEdgeFieldMapping(mapped)).toEqual(mapping);
    expect(edge.data?.fieldMapping).toBeUndefined();

    const cleared = withFieldMapping(mapped, null);
    expect(cleared.data).not.toHaveProperty("fieldMapping");
    expect(cleared.data?.targetHandle).toEqual(edge.data?.targetHandle);
    expect(getEdgeFieldMapping(cleared)).toBeNull();
  });

  it("leaves an edge without data alone", () => {
    const edge = { id: "e", source: "a", target: "b" } as EdgeType;
    expect(withFieldMapping(edge, createFieldMapping(["a"]))).toBe(edge);
  });
});

describe("reading a value", () => {
  const EVENT = {
    payload: {
      data: {
        from: "+15551234",
        "first name": "Ada",
        "a.b": "dotted",
        "0": "zero key",
      },
      items: [{ id: "first" }, { id: "last" }],
      // A Data nested in the output is recorded with its model fields.
      nested: { text_key: "text", data: { inner: "value" }, default_value: "" },
      empty: null,
    },
  };

  it.each([
    [["payload", "data", "from"], "+15551234"],
    [["payload", "data", "first name"], "Ada"],
    [["payload", "data", "a.b"], "dotted"],
    [["payload", "data", "0"], "zero key"],
    [["payload", "items", 0, "id"], "first"],
    [["payload", "items", -1, "id"], "last"],
    [["payload", "items", -2, "id"], "first"],
    [["payload", "nested", "inner"], "value"],
    [["payload", "empty"], null],
  ] as [FieldPath, unknown][])("reads %j", (path, expected) => {
    expect(lookupFieldPath(EVENT, path)).toEqual({
      found: true,
      value: expected,
    });
  });

  it.each([
    [["payload", "data", "to"], ["payload", "data"], "to"],
    [["payload", "items", 2], ["payload", "items"], 2],
    [["payload", "items", -3], ["payload", "items"], -3],
    [["payload", "items", "id"], ["payload", "items"], "id"],
    [["payload", "data", 0], ["payload", "data"], 0],
    [["payload", "data", "from", "x"], ["payload", "data", "from"], "x"],
    [["payload", "data", "from", 0], ["payload", "data", "from"], 0],
    [["payload", "empty", "x"], ["payload", "empty"], "x"],
    [["missing"], [], "missing"],
  ] as [FieldPath, FieldPath, string | number][])(
    "reports where %j stopped",
    (path, stoppedAt, segment) => {
      expect(lookupFieldPath(EVENT, path)).toMatchObject({
        found: false,
        stoppedAt,
        segment,
      });
    },
  );

  it("does not read inherited keys", () => {
    expect(lookupFieldPath({}, ["toString"])).toMatchObject({ found: false });
  });

  it("reads rows of a table output", () => {
    expect(lookupFieldPath([{ id: 1 }, { id: 2 }], [1, "id"])).toEqual({
      found: true,
      value: 2,
    });
  });

  it("unwraps an empty Data recorded whole", () => {
    const recorded = { text_key: "text", data: { a: 1 }, default_value: "" };
    expect(normalizeSampleValue(recorded)).toEqual({ a: 1 });
    expect(lookupFieldPath(recorded, ["a"])).toEqual({ found: true, value: 1 });
    expect(normalizeSampleValue({ data: { a: 1 } })).toEqual({
      data: { a: 1 },
    });
  });

  it("reads a nested Data the way a run does", () => {
    expect(lookupFieldPath(EVENT, ["payload", "nested"])).toEqual({
      found: true,
      value: { inner: "value" },
    });
    expect(
      lookupFieldPath(EVENT, ["payload", "nested", "data", "inner"]),
    ).toMatchObject({
      found: false,
      stoppedAt: ["payload", "nested"],
      segment: "data",
    });
    expect(
      lookupFieldPath(
        [{ text_key: "text", data: { id: 7 }, default_value: null }],
        [0, "id"],
      ),
    ).toEqual({ found: true, value: 7 });
  });

  it("reads a payload that only looks like a Data as it is", () => {
    const payload = { data: { from: "+15551234" }, text_key: "body" };

    expect(normalizeSampleValue(payload)).toBe(payload);
    expect(lookupFieldPath({ payload }, ["payload", "data", "from"])).toEqual({
      found: true,
      value: "+15551234",
    });
  });
});

describe("which inputs take a mapped value", () => {
  type Case = [string, Record<string, unknown> | null, boolean, string[]];
  const CASES: Case[] = [
    ["StrInput", { type: "str", _input_type: "StrInput" }, false, ["text"]],
    [
      "MessageTextInput",
      { type: "str", input_types: ["Message"] },
      false,
      ["text"],
    ],
    [
      "a str field that also takes Data",
      { type: "str", input_types: ["Message", "Data"] },
      false,
      ["text"],
    ],
    ["IntInput", { type: "int" }, false, ["integer"]],
    ["FloatInput", { type: "float" }, false, ["number"]],
    ["BoolInput", { type: "bool" }, false, ["boolean"]],
    [
      "JSONInput",
      { type: "other", input_types: ["Data", "JSON"] },
      false,
      ["json"],
    ],
    ["JSON only", { type: "other", input_types: ["JSON"] }, false, ["json"]],
    [
      "DataFrameInput",
      { type: "other", input_types: ["DataFrame", "Table"] },
      false,
      ["table"],
    ],
    [
      "TableInput",
      { type: "table", input_types: ["DataFrame", "Table"] },
      false,
      ["table"],
    ],
    [
      "Parser",
      { type: "other", input_types: ["DataFrame", "Table", "Data", "JSON"] },
      false,
      ["json", "table"],
    ],
    [
      "Loop",
      { type: "other", input_types: ["DataFrame", "Table", "Data", "Message"] },
      false,
      ["json", "table", "message"],
    ],
    [
      "Chat Output",
      {
        type: "other",
        input_types: ["Data", "JSON", "DataFrame", "Table", "Message"],
      },
      false,
      ["json", "table", "message"],
    ],
    [
      "JSON or Message",
      { type: "other", input_types: ["Data", "Message"] },
      false,
      ["json", "message"],
    ],
    [
      "a tool mode field on a normal node",
      { type: "str", tool_mode: true },
      false,
      ["text"],
    ],
    [
      "a global variable field",
      { type: "str", load_from_db: true },
      false,
      ["text"],
    ],
    ["a secret", { type: "str", password: true }, false, []],
    ["a list", { type: "str", list: true }, false, []],
    ["an int list", { type: "int", list: true }, false, []],
    ["an advanced field", { type: "str", advanced: true }, false, []],
    [
      "a tool mode field in tool mode",
      { type: "str", tool_mode: true },
      true,
      [],
    ],
    ["a dropdown", { type: "str", options: ["a", "b"] }, false, []],
    ["an empty dropdown", { type: "str", options: [] }, false, []],
    ["a tools handle", { type: "other", input_types: ["Tool"] }, false, []],
    ["tools", { type: "tools" }, false, []],
    ["a file", { type: "file", input_types: ["Data"] }, false, []],
    ["code", { type: "code" }, false, []],
    ["a model", { type: "model", input_types: ["LanguageModel"] }, false, []],
    ["a connection", { type: "connection_ref" }, false, []],
    ["auth", { type: "auth" }, false, []],
    ["a prompt", { type: "prompt", input_types: ["Data"] }, false, []],
    ["mustache", { type: "mustache", input_types: ["Data"] }, false, []],
    ["mcp", { type: "mcp", input_types: ["Data"] }, false, []],
    ["connect", { type: "connect", input_types: ["Data"] }, false, []],
    ["a dict", { type: "dict" }, false, []],
    [
      "a Message handle",
      { type: "other", input_types: ["Message"] },
      false,
      [],
    ],
    [
      "a model handle",
      { type: "other", input_types: ["LanguageModel"] },
      false,
      [],
    ],
    ["no such field", null, false, []],
  ];

  it.each(CASES)("%s", (_label, field, nodeToolMode, kinds) => {
    expect(getMappingTargetKinds(field as never, nodeToolMode)).toEqual(kinds);
    expect(getMappingTargetProblem(field as never, nodeToolMode) === null).toBe(
      kinds.length > 0,
    );
  });

  it.each([
    [{ type: "str", password: true }, false, "secret"],
    [{ type: "str", list: true }, false, "list"],
    [{ type: "str", advanced: true }, false, "advanced"],
    [{ type: "str", tool_mode: true }, true, "toolMode"],
    [{ type: "str", options: ["a"] }, false, "dropdown"],
    [{ type: "other", input_types: ["Tool"] }, false, "tools"],
    [{ type: "file" }, false, "unsupportedType"],
    [null, false, "missingField"],
  ])("says why %j can't take one", (field, nodeToolMode, problem) => {
    expect(getMappingTargetProblem(field as never, nodeToolMode)).toBe(problem);
  });

  it.each([
    [["JSON"], true],
    [["Data"], true],
    [["Table"], true],
    [["DataFrame"], true],
    [["Message", "Data"], true],
    [["Message"], false],
    [["LanguageModel"], false],
    [[], false],
    [undefined, false],
  ])("treats output types %j as structured: %s", (types, expected) => {
    expect(isStructuredOutputTypes(types)).toBe(expected);
  });

  it("can't fall back to a field's saved global variable", () => {
    expect(canFallBackToSavedValue({ load_from_db: true, value: "KEY" })).toBe(
      false,
    );
    expect(canFallBackToSavedValue({ load_from_db: true, value: "" })).toBe(
      true,
    );
    expect(canFallBackToSavedValue({ value: "KEY" })).toBe(true);
  });
});

describe("which connections can carry a mapping", () => {
  const nodes = [sourceNode(), targetNode()];

  it("maps from a component's structured output", () => {
    expect(getMappableSourceOutput(nodes[0], "output_data")?.name).toBe(
      "output_data",
    );
    expect(
      canMapConnection(SOURCE_HANDLE, targetHandleFor("to_number"), nodes),
    ).toBe(true);
    expect(
      canMapConnection(SOURCE_HANDLE, targetHandleFor("retries"), nodes),
    ).toBe(true);
  });

  it("refuses an output that is not structured or is a loop", () => {
    expect(
      getMappableSourceOutput(
        sourceNode({ types: ["Message"], selected: "Message" }),
        "output_data",
      ),
    ).toBeUndefined();
    expect(
      getMappableSourceOutput(sourceNode({ allows_loop: true }), "output_data"),
    ).toBeUndefined();
    expect(getMappableSourceOutput(sourceNode(), "missing")).toBeUndefined();
  });

  it("refuses a source that is not a component vertex", () => {
    expect(
      getMappableSourceOutput(sourceNode({}, {}), "output_data"),
    ).toBeUndefined();
  });

  it("refuses inputs that can't take a mapped value", () => {
    expect(
      canMapConnection(SOURCE_HANDLE, targetHandleFor("api_key"), nodes),
    ).toBe(false);
  });

  it("still maps a field an agent doesn't fill on a tool mode component", () => {
    expect(
      canMapConnection(SOURCE_HANDLE, targetHandleFor("to_number"), [
        sourceNode(),
        targetNode({ tool_mode: true }),
      ]),
    ).toBe(true);
  });

  it("refuses a loop feedback target", () => {
    expect(
      canMapConnection(
        SOURCE_HANDLE,
        {
          id: "Loop-1",
          name: "item",
          output_types: ["Data"],
          dataType: "Loop",
        } as never,
        nodes,
      ),
    ).toBe(false);
  });
});

describe("converting a value", () => {
  const CONVERSIONS: [string, unknown, FieldMappingTargetKind, unknown][] = [
    ["text-string", "+15551234", "text", "+15551234"],
    ["text-int", 3, "text", "3"],
    ["text-float", 2.5, "text", "2.5"],
    ["text-true", true, "text", "true"],
    ["text-false", false, "text", "false"],
    ["text-null", null, "text", ""],
    ["text-object", { a: 1, b: [1, "x"] }, "text", '{"a":1,"b":[1,"x"]}'],
    ["text-list", [1, 2], "text", "[1,2]"],
    ["text-unicode", { name: "Zoë" }, "text", '{"name":"Zoë"}'],
    ["int-int", 42, "integer", 42],
    ["int-negative", -3, "integer", -3],
    ["int-whole-float", 4.0, "integer", 4],
    ["int-text", "42", "integer", 42],
    ["int-padded-text", " 42 ", "integer", 42],
    ["int-exponent-text", "1e3", "integer", 1000],
    ["int-whole-decimal-text", "7.0", "integer", 7],
    ["number-float", 2.5, "number", 2.5],
    ["number-int", 3, "number", 3],
    ["number-text", "2.5", "number", 2.5],
    ["number-leading-dot", "-.5", "number", -0.5],
    ["bool-true", true, "boolean", true],
    ["bool-false", false, "boolean", false],
    ["bool-text-upper", "TRUE", "boolean", true],
    ["bool-text-padded", " false ", "boolean", false],
    ["json-object", { a: 1 }, "json", { a: 1 }],
    ["json-wraps-a-scalar", "hi", "json", { result: "hi" }],
    ["json-wraps-null", null, "json", { result: null }],
    ["table-rows", [{ a: 1 }], "table", [{ a: 1 }]],
    ["table-empty", [], "table", []],
    ["message-text", 3, "message", "3"],
  ];

  it.each(CONVERSIONS)("%s", (_id, value, kind, expected) => {
    expect(convertMappedValue(value, kind)).toEqual(expected);
  });

  const INCOMPATIBLE: [string, unknown, FieldMappingTargetKind, string][] = [
    ["int-bool", true, "integer", "integer"],
    ["int-fraction", 2.5, "integer", "integer"],
    ["int-text", "abc", "integer", "integer"],
    ["int-fraction-text", "2.5", "integer", "integer"],
    ["int-empty", "", "integer", "integer"],
    ["int-underscore", "1_000", "integer", "integer"],
    ["int-null", null, "integer", "integer"],
    ["int-object", { a: 1 }, "integer", "integer"],
    ["number-bool", false, "number", "number"],
    ["number-nan-text", "nan", "number", "number"],
    ["number-overflow-text", "1e999", "number", "number"],
    ["number-infinity", Number.POSITIVE_INFINITY, "number", "number"],
    ["number-list", [1], "number", "number"],
    ["bool-yes", "yes", "boolean", "boolean"],
    ["bool-one", 1, "boolean", "boolean"],
    ["bool-null", null, "boolean", "boolean"],
    ["table-object", { a: 1 }, "table", "table"],
    ["table-scalars", [1, 2], "table", "table"],
  ];

  it.each(INCOMPATIBLE)("refuses %s", (_id, value, kind, expected) => {
    expect(() => convertMappedValue(value, kind)).toThrow(
      IncompatibleValueError,
    );
    try {
      convertMappedValue(value, kind);
    } catch (error) {
      expect((error as IncompatibleValueError).expected).toBe(expected);
    }
  });

  const SHAPES: [
    string,
    FieldMappingTargetKind[],
    unknown,
    FieldMappingTargetKind,
  ][] = [
    ["parser-rows", ["json", "table"], [{ n: "a" }, { n: "b" }], "table"],
    ["loop-rows", ["json", "table", "message"], [{ n: "a" }], "table"],
    ["empty-list", ["json", "table", "message"], [], "table"],
    ["rows-without-a-table", ["json", "message"], [{ n: "a" }], "json"],
    ["object", ["json", "table", "message"], { a: 1 }, "json"],
    ["text-to-message", ["json", "table", "message"], "hello", "message"],
    ["number-to-message", ["json", "table", "message"], 3, "message"],
    ["bool-to-message", ["json", "table", "message"], true, "message"],
    ["null-to-message", ["json", "table", "message"], null, "message"],
    ["text-without-a-message", ["json", "table"], "hello", "json"],
    ["scalar-list", ["json", "table", "message"], [1, 2], "json"],
    ["object-without-json", ["table", "message"], { a: 1 }, "message"],
    ["table-only", ["table"], "hello", "table"],
    ["json-only", ["json"], [{ n: "a" }], "json"],
    ["text-field", ["text"], { a: 1 }, "text"],
  ];

  it.each(SHAPES)("chooses a kind by shape: %s", (_id, kinds, value, kind) => {
    expect(chooseTargetKind(value, kinds)).toBe(kind);
  });

  it("needs a kind to choose from", () => {
    expect(() => chooseTargetKind("x", [])).toThrow();
  });

  it("previews what a run passes, flagging JSON text", () => {
    expect(previewConversion({ a: 1 }, ["text"])).toEqual({
      ok: true,
      kind: "text",
      value: '{"a":1}',
      asJsonText: true,
    });
    expect(previewConversion("3", ["integer"])).toEqual({
      ok: true,
      kind: "integer",
      value: 3,
      asJsonText: false,
    });
    expect(previewConversion("abc", ["integer"])).toEqual({
      ok: false,
      kind: "integer",
      expected: "integer",
    });
    expect(previewConversion("x", [])).toBeNull();
  });
});

describe("samples", () => {
  it("reads the latest build of the output", () => {
    const pool = flowPoolWith({ stale: true });
    pool[SOURCE_ID].push({
      ...pool[SOURCE_ID][0],
      data: {
        outputs: { output_data: { message: SAMPLE_EVENT, type: "object" } },
      },
    } as never);

    expect(getLatestOutputSample(pool, SOURCE_ID, "output_data")).toEqual({
      value: SAMPLE_EVENT,
    });
  });

  it("unwraps an empty Data and skips errors and scalars", () => {
    expect(
      getLatestOutputSample(
        flowPoolWith({ text_key: "text", data: { a: 1 }, default_value: "" }),
        SOURCE_ID,
        "output_data",
      ),
    ).toEqual({ value: { a: 1 } });
    expect(
      getLatestOutputSample(
        flowPoolWith({ errorMessage: "boom" }, { type: "error" }),
        SOURCE_ID,
        "output_data",
      ),
    ).toBeUndefined();
    expect(
      getLatestOutputSample(flowPoolWith("text"), SOURCE_ID, "output_data"),
    ).toBeUndefined();
    expect(
      getLatestOutputSample(undefined, SOURCE_ID, "output_data"),
    ).toBeUndefined();
    expect(
      getLatestOutputSample(flowPoolWith(SAMPLE_EVENT), SOURCE_ID, "other"),
    ).toBeUndefined();
  });

  it("shows a Data nested anywhere in the output as its fields", () => {
    const recorded = (data: Record<string, unknown>) => ({
      text_key: "text",
      data,
      default_value: "",
    });

    expect(
      getLatestOutputSample(
        flowPoolWith({
          inner: recorded({ x: 1 }),
          rows: [recorded({ id: 2 }), { id: 3 }],
        }),
        SOURCE_ID,
        "output_data",
      ),
    ).toEqual({ value: { inner: { x: 1 }, rows: [{ id: 2 }, { id: 3 }] } });
  });

  it("checks a mapping against the sample", () => {
    const sample = { value: SAMPLE_EVENT };
    expect(checkMappingAgainstSample(undefined, ["payload"], ["text"])).toBe(
      "noSample",
    );
    expect(
      checkMappingAgainstSample(sample, ["payload", "data", "from"], ["text"]),
    ).toBe("ok");
    expect(
      checkMappingAgainstSample(sample, ["payload", "data", "cc"], ["text"]),
    ).toBe("missing");
    expect(
      checkMappingAgainstSample(
        sample,
        ["payload", "data", "count"],
        ["integer"],
      ),
    ).toBe("ok");
    expect(
      checkMappingAgainstSample(
        sample,
        ["payload", "data", "body"],
        ["integer"],
      ),
    ).toBe("incompatible");
  });
});
