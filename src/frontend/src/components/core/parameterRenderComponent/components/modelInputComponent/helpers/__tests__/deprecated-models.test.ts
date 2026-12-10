import type { ModelProviderWithStatus } from "@/controllers/API/queries/models/use-get-model-providers";
import type { ModelOption } from "../../types";
import {
  isSavedModelDeprecated,
  withoutDeprecatedModels,
} from "../deprecated-models";

const row = (
  model_name: string,
  metadata: Record<string, unknown> = { model_type: "llm" },
) => ({ model_name, metadata });

const deprecatedRow = (model_name: string, model_type = "llm") =>
  row(model_name, { model_type, deprecated: true });

const provider = (
  name: string,
  models: ModelProviderWithStatus["models"],
  overrides: Partial<ModelProviderWithStatus> = {},
): ModelProviderWithStatus => ({
  provider: name,
  is_enabled: true,
  is_configured: true,
  models,
  ...overrides,
});

const saved = (name: string, providerName = "OpenAI"): ModelOption => ({
  name,
  icon: "OpenAI",
  provider: providerName,
  metadata: { model_type: "llm" },
});

describe("withoutDeprecatedModels", () => {
  it("drops deprecated rows and keeps the rest in order", () => {
    const catalog = [
      provider("OpenAI", [
        row("gpt-4o-mini"),
        deprecatedRow("gpt-3.5-turbo"),
        row("gpt-4o"),
      ]),
    ];

    expect(withoutDeprecatedModels(catalog)).toEqual([
      provider("OpenAI", [row("gpt-4o-mini"), row("gpt-4o")]),
    ]);
  });

  it("drops a provider whose catalog rows are all deprecated, as /api/v1/models does by default", () => {
    const catalog = [
      provider("Legacy", [deprecatedRow("old-1"), deprecatedRow("old-2")]),
      provider("OpenAI", [row("gpt-4o-mini")]),
    ];

    expect(
      withoutDeprecatedModels(catalog).map((entry) => entry.provider),
    ).toEqual(["OpenAI"]);
  });

  it("keeps a provider that lists no models at all", () => {
    // Live-discovery providers are listed with an empty catalog until set up.
    const vllm = provider("vLLM", [], {
      is_configured: false,
      live_discovery: true,
    });

    expect(withoutDeprecatedModels([vllm])).toEqual([vllm]);
  });

  it("returns the same array when nothing is deprecated", () => {
    const catalog = [provider("OpenAI", [row("gpt-4o-mini")])];

    expect(withoutDeprecatedModels(catalog)).toBe(catalog);
  });
});

describe("isSavedModelDeprecated", () => {
  const catalog = [
    provider("OpenAI", [row("gpt-4o-mini"), deprecatedRow("gpt-3.5-turbo")]),
    provider("IBM WatsonX", [deprecatedRow("granite-13b-chat-v2")]),
  ];

  it("is true when the catalog flags the saved model deprecated", () => {
    expect(
      isSavedModelDeprecated({
        savedValue: saved("gpt-3.5-turbo"),
        providers: catalog,
        modelType: "llm",
      }),
    ).toBe(true);
  });

  it("is false for a model the catalog still supports", () => {
    expect(
      isSavedModelDeprecated({
        savedValue: saved("gpt-4o-mini"),
        providers: catalog,
        modelType: "llm",
      }),
    ).toBe(false);
  });

  it("only matches the saved model's own provider", () => {
    expect(
      isSavedModelDeprecated({
        savedValue: saved("gpt-3.5-turbo", "Azure OpenAI"),
        providers: catalog,
        modelType: "llm",
      }),
    ).toBe(false);
  });

  it("matches a provider saved under its alias", () => {
    expect(
      isSavedModelDeprecated({
        savedValue: saved("granite-13b-chat-v2", "IBM watsonx.ai"),
        providers: catalog,
        modelType: "llm",
      }),
    ).toBe(true);
  });

  it("never treats a deprecated decision row as the saved language model", () => {
    expect(
      isSavedModelDeprecated({
        savedValue: saved("router-v1"),
        providers: [
          provider("OpenAI", [deprecatedRow("router-v1", "decision")]),
        ],
        modelType: "llm",
      }),
    ).toBe(false);
  });

  it("is false without a saved provider or catalog", () => {
    expect(
      isSavedModelDeprecated({
        savedValue: { name: "gpt-3.5-turbo", icon: "OpenAI", provider: "" },
        providers: catalog,
        modelType: "llm",
      }),
    ).toBe(false);
    expect(
      isSavedModelDeprecated({
        savedValue: saved("gpt-3.5-turbo"),
        providers: undefined,
        modelType: "llm",
      }),
    ).toBe(false);
  });
});
