import { renderHook } from "@testing-library/react";
import { useAutoSelectModel } from "../useAutoSelectModel";

/**
 * LE-2168: a fresh Language Model / Agent node pre-selected `flatOptions[0]`.
 * Providers count as enabled as soon as a credential exists — Langflow harvests
 * GOOGLE_API_KEY / OPENAI_API_KEY / ANTHROPIC_API_KEY from the environment and
 * never validates them — so an empty field advertised a provider the user never
 * set up (Gemini when only Google was present, Claude when Anthropic sorted first).
 */

const ANTHROPIC = {
  name: "claude-opus-5",
  provider: "Anthropic",
  icon: "Anthropic",
  metadata: {},
};
const OPENAI = {
  name: "gpt-4o-mini",
  provider: "OpenAI",
  icon: "OpenAI",
  metadata: {},
};

const PROVIDERS = [
  { provider: "Anthropic", is_configured: true, is_enabled: true },
  { provider: "OpenAI", is_configured: true, is_enabled: true },
] as never;

const renderAutoSelect = (
  overrides: Partial<Parameters<typeof useAutoSelectModel>[0]> = {},
) => {
  const handleOnNewValue = jest.fn();

  renderHook(() =>
    useAutoSelectModel({
      flatOptions: [ANTHROPIC, OPENAI],
      value: [],
      handleOnNewValue,
      isConnectionMode: false,
      providers: PROVIDERS,
      modelStatusIsReliable: true,
      modelType: "llm",
      ...overrides,
    }),
  );

  return handleOnNewValue;
};

describe("useAutoSelectModel", () => {
  beforeEach(() => {
    jest.clearAllMocks();
  });

  it("should_not_select_a_model_when_the_field_is_empty", () => {
    expect(renderAutoSelect()).not.toHaveBeenCalled();
  });

  it("should_not_select_a_model_when_the_value_is_undefined", () => {
    expect(renderAutoSelect({ value: undefined })).not.toHaveBeenCalled();
  });

  it("should_never_replace_a_stale_decision_model", () => {
    // The replacement would be another provider, which would then receive the
    // flow's messages; the user picks decision models (LE-3129).
    const staleDecision = {
      name: "jev-retired",
      provider: "OpenAI",
      icon: "OpenAI",
      metadata: {},
    };
    expect(
      renderAutoSelect({ value: [staleDecision], modelType: "decision" }),
    ).not.toHaveBeenCalled();
    expect(
      renderAutoSelect({ value: [staleDecision], modelType: "llm" }),
    ).toHaveBeenCalledWith({ value: [expect.objectContaining(ANTHROPIC)] });
  });

  it("clears a decision model its configured provider lists but the field no longer offers", () => {
    // Switched off in Model Providers: cleared, never swapped for another provider's (LE-3117 F4).
    const switchedOff = {
      name: "jev-latest",
      provider: "TypeSafe",
      icon: "TypeSafe",
      metadata: { model_type: "decision" },
    };
    const providers = [
      {
        provider: "TypeSafe",
        is_configured: true,
        is_enabled: true,
        models: [
          { model_name: "jev-latest", metadata: { model_type: "decision" } },
        ],
      },
    ] as never;
    expect(
      renderAutoSelect({
        value: [switchedOff],
        modelType: "decision",
        providers,
      }),
    ).toHaveBeenCalledWith({ value: [] });
    expect(
      renderAutoSelect({
        value: [switchedOff],
        modelType: "decision",
        providers,
        isConnectionMode: true,
      }),
    ).not.toHaveBeenCalled();
    expect(
      renderAutoSelect({
        value: [switchedOff],
        modelType: "decision",
        providers,
        flatOptions: [switchedOff],
      }),
    ).not.toHaveBeenCalled();
  });

  it("should_keep_a_valid_selection_untouched", () => {
    expect(renderAutoSelect({ value: [OPENAI] })).not.toHaveBeenCalled();
  });

  it("keeps a canonical WatsonX selection when the component option uses the legacy provider name", () => {
    const canonicalSaved = {
      name: "ibm/granite-3",
      provider: "IBM WatsonX",
      icon: "IBMWatsonx",
      metadata: {},
    };
    const legacyOption = {
      ...canonicalSaved,
      provider: "IBM watsonx.ai",
    };

    const handleOnNewValue = renderAutoSelect({
      flatOptions: [legacyOption, ANTHROPIC],
      value: [canonicalSaved],
      providers: [
        {
          provider: "IBM WatsonX",
          is_configured: true,
          is_enabled: true,
        },
      ] as never,
      enabledModels: { "IBM WatsonX": { "ibm/granite-3": true } },
    });

    expect(handleOnNewValue).not.toHaveBeenCalled();
  });

  it("should_replace_a_selection_whose_provider_no_longer_offers_it", () => {
    const handleOnNewValue = renderAutoSelect({
      value: [{ ...ANTHROPIC, name: "claude-retired" }],
    });

    expect(handleOnNewValue).toHaveBeenCalledTimes(1);
    expect(handleOnNewValue.mock.calls[0][0].value[0].name).toBe(
      "claude-opus-5",
    );
  });

  it("keeps a saved model whose provider has no key instead of switching provider (LE-3741)", () => {
    const handleOnNewValue = renderAutoSelect({
      flatOptions: [OPENAI],
      value: [ANTHROPIC],
      providers: [
        { provider: "Anthropic", is_configured: false, is_enabled: false },
        { provider: "OpenAI", is_configured: true, is_enabled: true },
      ] as never,
    });

    expect(handleOnNewValue).not.toHaveBeenCalled();
  });

  it("should_not_act_while_provider_status_is_still_loading", () => {
    const handleOnNewValue = renderAutoSelect({
      value: [{ ...ANTHROPIC, name: "claude-retired" }],
      modelStatusIsReliable: false,
    });

    expect(handleOnNewValue).not.toHaveBeenCalled();
  });
});

describe("useAutoSelectModel — restricted saved model (LE-1960)", () => {
  const GRANITE = {
    name: "granite-4-h-small",
    provider: "IBM WatsonX",
    icon: "IBMWatsonx",
    metadata: {},
  };
  const RESTRICTED_PROVIDERS = [
    { provider: "Anthropic", is_configured: true, is_enabled: true },
    // Configured, but the saved model is neither listed nor known to the
    // user's enabled-models map: an administrator hid it.
    {
      provider: "IBM WatsonX",
      is_configured: true,
      is_enabled: true,
      models: [],
    },
  ] as never;

  it("keeps a saved model that is no longer offered instead of swapping it silently", () => {
    const handleOnNewValue = renderAutoSelect({
      flatOptions: [ANTHROPIC, OPENAI],
      value: [GRANITE],
      providers: RESTRICTED_PROVIDERS,
      enabledModels: { Anthropic: { "claude-opus-5": true } },
    });

    expect(handleOnNewValue).not.toHaveBeenCalled();
  });

  it("still replaces a model the user merely deactivated", () => {
    const handleOnNewValue = renderAutoSelect({
      flatOptions: [ANTHROPIC, OPENAI],
      value: [GRANITE],
      providers: RESTRICTED_PROVIDERS,
      enabledModels: {
        Anthropic: { "claude-opus-5": true },
        "IBM WatsonX": { "granite-4-h-small": false },
      },
    });

    expect(handleOnNewValue).toHaveBeenCalledTimes(1);
    expect(handleOnNewValue.mock.calls[0][0].value[0].name).toBe(
      "claude-opus-5",
    );
  });
});
