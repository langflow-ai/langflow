import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { axe } from "@/utils/a11y-test";
import {
  EvidenceInspection,
  findInspectionEvidence,
  findOutputInspection,
} from "../EvidenceInspection";
import GuardrailsInspection from "../GuardrailsInspection";
import { findGuardrailsEvidence } from "../guardrails-evidence";
import fixtures from "./guardrails-decision-fixtures.json";

const renderFixture = (value: unknown) =>
  render(<GuardrailsInspection evidence={findGuardrailsEvidence(value)!} />);

const row = (category: string) =>
  within(screen.getByTestId(`guardrails-row-${category}`));

describe("GuardrailsInspection", () => {
  describe("verdict and reason", () => {
    it("names the category that crossed the block threshold", () => {
      // Act
      renderFixture(fixtures.blocked);

      // Assert
      expect(screen.getByTestId("guardrails-verdict")).toHaveTextContent(
        "Blocked",
      );
      expect(screen.getByTestId("guardrails-output")).toHaveTextContent(
        "Output: Fail",
      );
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "Jailbreak had a 91% chance of a violation, at or above the 75% block threshold.",
      );
      expect(row("jailbreak").getByText("Blocked")).toBeInTheDocument();
      expect(row("pii").getByText("Passed")).toBeInTheDocument();
    });

    it("shows a flagged category that the configured action blocked", () => {
      // Act
      renderFixture(fixtures.medium_blocked);

      // Assert
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "Prompt Injection was flagged, and the configured action blocked the text.",
      );
      expect(row("prompt_injection").getByText("Flagged")).toBeInTheDocument();
    });

    it("says how many checks passed when every check answered", () => {
      // Act
      renderFixture(fixtures.allowed);

      // Assert
      expect(screen.getByTestId("guardrails-verdict")).toHaveTextContent(
        "Passed",
      );
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "All 3 checks were below the 75% block threshold.",
      );
      expect(screen.queryByTestId("guardrails-incomplete")).toBeNull();
    });

    it("explains a block from AI checks' heuristic before any request", () => {
      // Act
      renderFixture(fixtures.ai_checks_heuristic_block);

      // Assert
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "A jailbreak or prompt injection pattern matched before any model check was sent.",
      );
      expect(row("pii").getByText("Not checked")).toBeInTheDocument();
    });
  });

  describe("incomplete runs", () => {
    it("never reads a pass with an unanswered check as all-clear", () => {
      // Act
      renderFixture(fixtures.incomplete_fail_open);

      // Assert
      expect(screen.getByTestId("guardrails-verdict")).toHaveTextContent(
        "Passed",
      );
      const notice = screen.getByTestId("guardrails-incomplete");
      expect(notice).toHaveTextContent("Incomplete evaluation");
      expect(notice).toHaveTextContent(
        "Checks not completed: 1. The text passed only because Block When a Check Fails to Run is off.",
      );
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "The answered checks (2) were below the 75% block threshold.",
      );
    });

    it("explains a fail-closed block and names the failure on its row", () => {
      // Act
      renderFixture(fixtures.incomplete_fail_closed);

      // Assert
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "The text was blocked because some checks could not be completed.",
      );
      expect(screen.getByTestId("guardrails-incomplete")).toHaveTextContent(
        "Checks not completed: 1.",
      );
      expect(row("jailbreak").getByText("Timed out")).toBeInTheDocument();
      expect(
        row("jailbreak").getByText("Evaluation failed"),
      ).toBeInTheDocument();
      expect(
        row("prompt_injection").getByText("Not checked"),
      ).toBeInTheDocument();
    });

    it("keeps a refusal apart from a failure and shows its reason on request", async () => {
      // Arrange
      const user = userEvent.setup();
      renderFixture(fixtures.refusal);

      // Act
      await user.click(row("jailbreak").getByText("Details"));

      // Assert
      expect(
        row("jailbreak").getByText("Refused by the provider"),
      ).toBeInTheDocument();
      expect(
        row("jailbreak").getByText("Score unavailable"),
      ).toBeInTheDocument();
      expect(
        row("jailbreak").getByText("I can't evaluate this request."),
      ).toBeVisible();
    });
  });

  describe("rules and the model", () => {
    it("shows a rule-only finding as its pattern, with no probability", () => {
      // Act
      renderFixture(fixtures.rules_decisive_skipped);

      // Assert
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "A rule matched PII, so no model checks were sent.",
      );
      expect(row("pii").getByText("Rule")).toBeInTheDocument();
      expect(row("pii").getByText("Matched: CREDIT_CARD")).toBeInTheDocument();
      expect(row("pii").queryByTestId("guardrails-probability")).toBeNull();
      expect(screen.queryByTestId("guardrails-note")).toBeNull();
      expect(screen.getByTestId("guardrails-requests")).toHaveTextContent(
        "No model requests sent",
      );
    });

    it("draws the model's probability, not the higher rule score", () => {
      // Act
      renderFixture(fixtures.deterministic_block_kept);

      // Assert
      expect(
        row("pii").getByTestId("guardrails-probability"),
      ).toHaveTextContent("2%");
      expect(row("pii").getByText("Rule + model")).toBeInTheDocument();
      expect(row("pii").getByText("Blocked")).toBeInTheDocument();
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "A rule matched PII. The model's 2% chance of a violation did not override it.",
      );
    });

    it("names a pattern rule's hits without printing its regular expressions", () => {
      // Act
      renderFixture(fixtures.pattern_rules_blocked);

      // Assert
      expect(
        row("jailbreak").getByText("Matched: compact, strong"),
      ).toBeInTheDocument();
      expect(row("jailbreak").getByText("Blocked")).toBeInTheDocument();
      expect(screen.getByTestId("guardrails-inspection")).not.toHaveTextContent(
        "\\bjailbreak",
      );
    });

    it("shows a Scope block, which only the rules can raise", () => {
      // Act
      renderFixture(fixtures.scope_blocked);

      // Assert
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "A rule matched Scope.",
      );
      expect(row("scope").getByText("Rule")).toBeInTheDocument();
      expect(
        row("scope").getByText("Matched: no_allowed_topic_matched"),
      ).toBeInTheDocument();
      expect(row("scope").getByText("Blocked")).toBeInTheDocument();
      expect(row("scope").queryByTestId("guardrails-probability")).toBeNull();
    });

    it("surfaces the sanitization refusal as the backend wrote it", () => {
      // Act
      renderFixture(fixtures.sanitize_refused);

      // Assert
      expect(
        screen.getByTestId("guardrails-sanitize-refused"),
      ).toHaveTextContent(
        "Semantic findings cannot be localized for safe sanitization",
      );
      expect(screen.getByTestId("guardrails-reason")).toHaveTextContent(
        "Sanitize was refused, so the text was blocked.",
      );
    });
  });

  describe("facts", () => {
    it("shows AI checks without a review stage and counts the requests", () => {
      // Act
      renderFixture(fixtures.ai_checks_blocked);

      // Assert
      expect(screen.getByTestId("guardrails-method")).toHaveTextContent(
        "AI checks",
      );
      expect(screen.getByTestId("guardrails-review-at")).toHaveTextContent(
        "No review stage in AI checks",
      );
      expect(screen.getByTestId("guardrails-requests")).toHaveTextContent(
        "2 of 2 answered · 594 tokens",
      );
      expect(screen.getByTestId("guardrails-legend")).not.toHaveTextContent(
        "Review threshold",
      );
    });

    it("shows a provider's missing confidence as not reported, never 0", async () => {
      // Arrange
      const user = userEvent.setup();
      renderFixture(fixtures.refusal);

      // Act
      await user.click(row("pii").getByText("Details"));

      // Assert
      expect(row("pii").getByText("Not reported")).toBeVisible();
    });

    it("shows a stopped run from its log", () => {
      // Act
      renderFixture([fixtures.configuration_stopped]);

      // Assert
      expect(screen.getByTestId("guardrails-verdict")).toHaveTextContent(
        "Stopped",
      );
      expect(screen.queryByTestId("guardrails-output")).toBeNull();
      expect(screen.getByTestId("guardrails-incomplete")).toHaveTextContent(
        "Checks not completed: 1. The run stopped, so there is no result.",
      );
      expect(row("jailbreak").getByText("Access refused")).toBeInTheDocument();
    });
  });

  describe("accessibility", () => {
    it.each([
      "blocked",
      "incomplete_fail_open",
      "rules_decisive_skipped",
      "ai_checks_failed",
    ] as const)("has no axe violations for %s", async (name) => {
      // Arrange
      const { container } = renderFixture(fixtures[name]);

      // Act
      const results = await axe(container);

      // Assert
      expect(results).toHaveNoViolations();
    });

    it("labels the section by its heading and captions the table", () => {
      // Act
      renderFixture(fixtures.blocked);

      // Assert
      expect(
        screen.getByRole("region", { name: "Guardrails checks" }),
      ).toBeInTheDocument();
      expect(
        screen.getByRole("table", {
          name: "Each category's check, its evidence and result",
        }),
      ).toBeInTheDocument();
    });

    it("reaches each row's details with Tab", async () => {
      // Arrange
      const user = userEvent.setup();
      renderFixture(fixtures.blocked);
      const summaries = screen.getAllByText("Details");

      // Act
      await user.tab();

      // Assert: the native <summary> is focusable; browsers open it with
      // Enter and Space (jsdom doesn't emulate that).
      expect(summaries[0]).toHaveFocus();
      expect(summaries.every((summary) => summary.tagName === "SUMMARY")).toBe(
        true,
      );
    });
  });
});

describe("findOutputInspection", () => {
  it("prefers the output's Guardrails result over its log", () => {
    // Act
    const found = findOutputInspection(
      fixtures.blocked,
      [fixtures.configuration_stopped],
      false,
    );

    // Assert
    expect(found).toMatchObject({
      kind: "guardrails",
      evidence: { result: "fail" },
    });
  });

  it("shows a Guardrails log alone only when the build failed", () => {
    // Act & Assert
    expect(
      findOutputInspection(
        { text: "ok" },
        [fixtures.configuration_stopped],
        false,
      ),
    ).toBeNull();
    expect(
      findOutputInspection(
        { text: "ok" },
        [fixtures.configuration_stopped],
        true,
      ),
    ).toMatchObject({ kind: "guardrails", evidence: { result: null } });
  });

  it("returns nothing for an ordinary output", () => {
    // Act & Assert
    expect(findInspectionEvidence({ text: "hello" }, [])).toBeNull();
  });

  it("renders the Guardrails panel for Guardrails evidence", () => {
    // Arrange
    const inspection = findInspectionEvidence(fixtures.allowed)!;

    // Act
    render(<EvidenceInspection inspection={inspection} />);

    // Assert
    expect(screen.getByTestId("guardrails-inspection")).toBeInTheDocument();
    expect(screen.queryByTestId("decision-inspection")).toBeNull();
  });
});
