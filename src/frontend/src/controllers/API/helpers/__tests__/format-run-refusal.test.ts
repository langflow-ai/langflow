import { formatRunFailure, formatRunRefusal } from "../format-run-refusal";

const coded = (
  code: string,
  message = "Raw backend message for developers.",
) => ({
  error: "Refused",
  code,
  message,
  flow_id: "flow-1",
});

describe("formatRunRefusal", () => {
  it.each([
    [
      400,
      "HITL_REQUIRES_BACKGROUND",
      "This flow waits for a human decision, and this run can't pause for one. Check the flow's Human Input components and tools that need approval.",
    ],
    [
      403,
      "FLOW_EXECUTE_FORBIDDEN",
      "You don't have permission to run this flow. Ask its owner for access.",
    ],
    [
      404,
      "FLOW_NOT_FOUND",
      "This flow wasn't found. It may have been deleted, or you may no longer have access to it.",
    ],
    [
      429,
      "RATE_LIMITED",
      "Too many runs in a short time. Wait a minute, then send your message again.",
    ],
  ])("should_map_%s_%s_to_readable_text", (status, code, expected) => {
    const text = formatRunRefusal(status, coded(code));

    expect(text).toBe(expected);
    expect(text).not.toContain("Raw backend message");
  });

  it("should_show_the_detail_message_when_the_code_is_unknown", () => {
    expect(
      formatRunRefusal(400, coded("SOMETHING_NEW", "Pick a different mode.")),
    ).toBe("Pick a different mode.");
  });

  it("should_show_the_generic_sentence_when_a_coded_detail_has_no_message", () => {
    expect(formatRunRefusal(400, { code: "SOMETHING_NEW" })).toBe(
      "The run was refused (HTTP 400).",
    );
    expect(formatRunRefusal(400, { code: "X", message: "   " })).toBe(
      "The run was refused (HTTP 400).",
    );
  });

  it.each([undefined, null, "", "   "])(
    "should_show_the_generic_sentence_when_detail_is_%p",
    (detail) => {
      expect(formatRunRefusal(502, detail)).toBe(
        "The run was refused (HTTP 502).",
      );
    },
  );

  it("should_keep_a_plain_string_detail", () => {
    expect(formatRunRefusal(503, "This instance is in maintenance mode.")).toBe(
      "This instance is in maintenance mode.",
    );
  });

  it("should_join_validation_messages_instead_of_printing_objects", () => {
    expect(
      formatRunRefusal(422, [{ msg: "flow_id is required" }, { msg: "bad" }]),
    ).toBe("flow_id is required; bad");
  });

  it("should_show_a_5xx_detail_message_and_never_the_raw_json", () => {
    const text = formatRunRefusal(500, {
      error: "Internal server error",
      code: "INTERNAL_SERVER_ERROR",
      message: "An unexpected error occurred.",
    });

    expect(text).toBe("An unexpected error occurred.");
    expect(text).not.toContain("{");
  });
});

describe("formatRunFailure", () => {
  it("should_map_an_http_refusal_by_its_code", () => {
    expect(
      formatRunFailure({
        response: { status: 429, data: { detail: { code: "RATE_LIMITED" } } },
      }),
    ).toBe(
      "Too many runs in a short time. Wait a minute, then send your message again.",
    );
  });

  it("should_keep_a_plain_message", () => {
    expect(formatRunFailure(new Error("  boom  "))).toBe("boom");
  });

  it.each([
    undefined,
    null,
    "boom",
    {},
    new Error(""),
    new Error('{"detail":"raw"}'),
    new Error("[object Object]"),
    new Error("<html>Bad Gateway</html>"),
  ])("should_use_the_generic_sentence_for_%p", (err) => {
    expect(formatRunFailure(err)).toBe("The run failed. Try again.");
  });
});
