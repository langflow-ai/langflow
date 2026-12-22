import { findDecisionEvidence } from "../decision-evidence";
import {
  findGuardrailsEvidence,
  GUARDRAILS_DECISION_EVIDENCE_LOG,
  isIncomplete,
} from "../guardrails-evidence";
// Result Data produced by the real Guardrails component and provider adapters
// (backend: guardrails_decision_fixtures.json); same data, Biome formatting.
import fixtures from "./guardrails-decision-fixtures.json";

// jsdom has no structuredClone; fixtures are plain JSON.
const clone = <T>(value: T): T => JSON.parse(JSON.stringify(value));

const statuses = (value: unknown) =>
  findGuardrailsEvidence(value)?.checks.map(({ category, status }) => [
    category,
    status,
  ]);

describe("findGuardrailsEvidence", () => {
  describe("Rules + AI", () => {
    it("reads each category as its own answered check when the text passes", () => {
      // Act
      const evidence = findGuardrailsEvidence(fixtures.allowed);

      // Assert
      expect(evidence).toMatchObject({
        method: "rules_and_ai",
        provider: "Perplexity",
        model: "pplx-decider-latest",
        result: "pass",
        blockThreshold: 0.75,
        reviewThreshold: 0.35,
      });
      expect(
        evidence?.checks.every((check) => check.status === "answered"),
      ).toBe(true);
      expect(isIncomplete(evidence!)).toBe(false);
    });

    it("keeps the model's probability apart from a higher rule score", () => {
      // Act
      const pii = findGuardrailsEvidence(
        fixtures.deterministic_block_kept,
      )?.checks.find((check) => check.category === "PII");

      // Assert
      expect(pii).toMatchObject({
        status: "answered",
        violationProbability: 0.02,
        rule: {
          score: 0.9,
          source: "heuristic+decision",
          matches: { CREDIT_CARD: 1 },
        },
        violation: true,
      });
    });

    it("lists a rules-only category when the rules decided and nothing was asked", () => {
      // Act
      const evidence = findGuardrailsEvidence(fixtures.rules_decisive_skipped);

      // Assert
      expect(evidence?.note).toBe("skipped (rules decisive)");
      expect(
        evidence?.checks.find((check) => check.category === "PII"),
      ).toMatchObject({
        status: "not_requested",
        violationProbability: null,
        rule: { score: 0.9, source: "heuristic" },
      });
      expect(isIncomplete(evidence!)).toBe(false);
    });

    it("reads rule matches whether the backend counts, lists or flags them", () => {
      // Arrange
      const matchesOf = (value: unknown, category: string) =>
        findGuardrailsEvidence(value)?.checks.find(
          (check) => check.category === category,
        )?.rule?.matches;

      // Act + Assert: PII counts each pattern.
      expect(matchesOf(fixtures.rules_decisive_skipped, "PII")).toEqual({
        CREDIT_CARD: 1,
      });
      // The pattern rules list their hits; the panel keeps how many, not which.
      expect(matchesOf(fixtures.pattern_rules_blocked, "Jailbreak")).toEqual({
        compact: 1,
        strong: 1,
      });
      expect(
        matchesOf(fixtures.pattern_rules_blocked, "Prompt Injection"),
      ).toEqual({ compact_override: 2, disallowed_urls: 1, override: 1 });
      // Scope sets a flag.
      expect(matchesOf(fixtures.scope_blocked, "Scope")).toEqual({
        no_allowed_topic_matched: 1,
      });
    });

    it("drops a match that is zero, empty or false", () => {
      // Arrange
      const value = {
        ...clone(fixtures.rules_decisive_skipped),
        detail: {
          PII: {
            score: 0.9,
            source: "heuristic",
            matches: { CREDIT_CARD: 1, EMAIL: 0, strong: [], flag: false },
          },
        },
      };

      // Act
      const pii = findGuardrailsEvidence(value)?.checks.find(
        (check) => check.category === "PII",
      );

      // Assert
      expect(pii?.rule?.matches).toEqual({ CREDIT_CARD: 1 });
    });

    it("marks a pass with an unanswered check as incomplete, never all-clear", () => {
      // Act
      const evidence = findGuardrailsEvidence(fixtures.incomplete_fail_open);
      const jailbreak = evidence?.checks.find(
        (check) => check.category === "Jailbreak",
      );

      // Assert
      expect(evidence?.result).toBe("pass");
      expect(isIncomplete(evidence!)).toBe(true);
      expect(jailbreak).toMatchObject({
        status: "failed",
        violationProbability: null,
        unverified: true,
        error: { category: "timeout" },
      });
    });

    it("keeps the provider's refusal reason on the refused check", () => {
      // Act
      const evidence = findGuardrailsEvidence(fixtures.refusal);

      // Assert
      expect(statuses(fixtures.refusal)).toEqual([
        ["Jailbreak", "refused"],
        ["PII", "answered"],
        ["Prompt Injection", "not_requested"],
      ]);
      expect(evidence?.checks[0].refusal).toBe(
        "I can't evaluate this request.",
      );
      expect(isIncomplete(evidence!)).toBe(true);
    });

    it("surfaces the sanitization refusal for semantic findings", () => {
      // Act
      const evidence = findGuardrailsEvidence(fixtures.sanitize_refused);

      // Assert
      expect(evidence?.sanitizationError).toBe(
        "Semantic findings cannot be localized for safe sanitization",
      );
      expect(evidence?.action).toBe("block");
    });
  });

  describe("AI checks", () => {
    it("has no rule stage and no review threshold", () => {
      // Act
      const evidence = findGuardrailsEvidence(fixtures.ai_checks_blocked);

      // Assert
      expect(evidence).toMatchObject({
        method: "ai_checks",
        result: "fail",
        reviewThreshold: null,
      });
      expect(evidence?.checks.every((check) => check.rule === null)).toBe(true);
    });

    it("keeps later categories unasked after a failed check", () => {
      // Act
      const evidence = findGuardrailsEvidence(fixtures.ai_checks_failed);

      // Assert
      expect(statuses(fixtures.ai_checks_failed)).toEqual([
        ["Jailbreak", "failed"],
        ["PII", "answered"],
        ["Prompt Injection", "not_requested"],
      ]);
      expect(evidence?.justification).toMatch(/could not complete/);
    });

    it("sends nothing when the heuristic blocks first", () => {
      // Act
      const evidence = findGuardrailsEvidence(
        fixtures.ai_checks_heuristic_block,
      );

      // Assert
      expect(evidence?.result).toBe("fail");
      expect(
        evidence?.checks.every((check) => check.status === "not_requested"),
      ).toBe(true);
      expect(isIncomplete(evidence!)).toBe(false);
    });
  });

  describe("where the evidence is", () => {
    it("reads the log a stopped run keeps, with no result", () => {
      // Arrange
      const logs = [[fixtures.configuration_stopped]];

      // Act
      const evidence = findGuardrailsEvidence(logs);

      // Assert
      expect(fixtures.configuration_stopped.name).toBe(
        GUARDRAILS_DECISION_EVIDENCE_LOG,
      );
      expect(evidence).toMatchObject({ result: null, method: "rules_and_ai" });
      expect(
        evidence?.checks.find((check) => check.status === "failed")?.error,
      ).toMatchObject({ category: "permission_denied" });
    });

    it("finds a result nested inside an output message", () => {
      // Act
      const evidence = findGuardrailsEvidence({
        message: { data: fixtures.blocked },
      });

      // Assert
      expect(evidence?.result).toBe("fail");
    });

    it("ignores Rules only and language model results", () => {
      // Act & Assert
      expect(findGuardrailsEvidence(fixtures.rules_only)).toBeNull();
      expect(
        findGuardrailsEvidence({
          text: "hi",
          result: "pass",
          justification: "",
        }),
      ).toBeNull();
    });

    it("is never read as a standalone Decision Model result", () => {
      // Act & Assert
      for (const fixture of Object.values(fixtures)) {
        expect(findDecisionEvidence(fixture)).toBeNull();
      }
    });
  });

  describe("malformed values", () => {
    it("drops a probability on a check that was not answered", () => {
      // Arrange
      const tampered = clone(fixtures.ai_checks_failed);
      tampered.decision_evaluation.categories.Jailbreak.violation_probability =
        0.9 as unknown as null;

      // Act
      const jailbreak = findGuardrailsEvidence(tampered)?.checks.find(
        (check) => check.category === "Jailbreak",
      );

      // Assert
      expect(jailbreak?.violationProbability).toBeNull();
    });

    it("treats out-of-range and non-numeric values as not reported", () => {
      // Arrange
      const tampered = clone(fixtures.allowed);
      const pii = tampered.decision_evaluation.categories.PII as Record<
        string,
        unknown
      >;
      pii.violation_probability = 1.5;
      pii.confidence = "high";
      pii.status = "maybe";

      // Act
      const check = findGuardrailsEvidence(tampered)?.checks.find(
        (row) => row.category === "PII",
      );

      // Assert
      expect(check).toMatchObject({
        status: null,
        violationProbability: null,
        confidence: null,
      });
    });

    it("does not throw on hostile shapes", () => {
      // Arrange
      const hostile = [
        null,
        42,
        "decision_model",
        { model_evaluator: "decision_model", decision_evaluation: [] },
        {
          grouping: "one_request_per_category",
          mapping: "violation_probability",
          categories: { "<img src=x onerror=alert(1)>": "nope" },
        },
      ];

      // Act & Assert
      expect(() => hostile.map(findGuardrailsEvidence)).not.toThrow();
      expect(findGuardrailsEvidence(hostile[4])?.checks[0]).toMatchObject({
        category: "<img src=x onerror=alert(1)>",
        status: null,
      });
    });
  });
});
