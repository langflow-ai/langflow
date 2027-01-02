import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import type { BaseInputProps } from "@/components/core/parameterRenderComponent/types";
import { useGetEnabledModels } from "@/controllers/API/queries/models/use-get-enabled-models";
import {
  type GetModelProvidersParams,
  useGetModelProviders,
} from "@/controllers/API/queries/models/use-get-model-providers";
import ModelInputComponent from "../index";
import type { ModelInputComponentType, ModelOption } from "../types";

Element.prototype.scrollIntoView = jest.fn();

jest.mock("@/stores/alertStore", () => ({
  __esModule: true,
  default: () => ({ setErrorData: jest.fn() }),
}));

jest.mock("@/stores/flowsManagerStore", () => ({
  __esModule: true,
  default: (selector: (state: { currentFlowId: string }) => unknown) =>
    selector({ currentFlowId: "flow-one" }),
}));

jest.mock("@/hooks/use-refresh-model-inputs", () => ({
  useRefreshModelInputs: () => ({
    refreshAllModelInputs: jest.fn(),
  }),
}));

jest.mock("@/stores/flowStore", () => {
  const state = {
    getNode: jest.fn(),
    setNode: jest.fn(),
    setFilterEdge: jest.fn(),
    setFilterType: jest.fn(),
    nodes: [],
    edges: [],
  };
  const hook = (selector?: (s: typeof state) => unknown) =>
    selector ? selector(state) : state;
  hook.getState = () => state;
  return { __esModule: true, default: hook };
});

jest.mock("@/stores/typesStore", () => ({
  useTypesStore: { getState: () => ({ data: {} }) },
}));

jest.mock("@/controllers/API/queries/models/use-get-model-providers", () => ({
  useGetModelProviders: jest.fn(),
}));

jest.mock("@/controllers/API/queries/models/use-get-enabled-models", () => ({
  useGetEnabledModels: jest.fn(),
}));

jest.mock("@/controllers/API/queries/nodes/use-post-template-value", () => ({
  usePostTemplateValue: jest.fn(() => ({ mutateAsync: jest.fn() })),
}));

jest.mock("@/CustomNodes/helpers/mutate-template", () => ({
  mutateTemplate: jest.fn(),
}));

jest.mock("@/modals/modelProviderModal", () => ({
  __esModule: true,
  default: () => null,
}));

jest.mock("@/components/common/genericIconComponent", () => ({
  __esModule: true,
  default: ({ name, className }: { name: string; className?: string }) => (
    <span data-testid={`icon-${name}`} className={className}>
      {name}
    </span>
  ),
}));

jest.mock("@/components/common/loadingTextComponent", () => ({
  __esModule: true,
  default: ({ text }: { text: string }) => (
    <span data-testid="loading-text">{text}</span>
  ),
}));

const SUPPORTED_MODEL = "gpt-4o-mini";
// lfx flags these OpenAI models deprecated, so /api/v1/models leaves them out
// unless the request asks for deprecated rows.
const DEPRECATED_MODELS = [
  "gpt-4.5-preview",
  "gpt-4-turbo-preview",
  "gpt-3.5-turbo",
];

const savedModel = (name: string): ModelOption => ({
  name,
  icon: "OpenAI",
  provider: "OpenAI",
  metadata: { model_type: "llm", tool_calling: true },
});

const catalogRow = (name: string, deprecated: boolean) => ({
  model_name: name,
  metadata: {
    model_type: "llm",
    tool_calling: true,
    ...(deprecated && { deprecated: true }),
  },
});

/**
 * Mirrors GET /api/v1/models: deprecated rows are only listed when the
 * request sets include_deprecated.
 */
const mockCatalog = () => {
  (useGetModelProviders as jest.Mock).mockImplementation(
    (params?: GetModelProvidersParams) => ({
      data: [
        {
          provider: "OpenAI",
          is_enabled: true,
          is_configured: true,
          icon: "OpenAI",
          models: [
            catalogRow(SUPPORTED_MODEL, false),
            ...(params?.includeDeprecated
              ? DEPRECATED_MODELS.map((name) => catalogRow(name, true))
              : []),
          ],
        },
      ],
      isLoading: false,
      isFetching: false,
    }),
  );
  // /api/v1/models/enabled_models lists deprecated models, always switched off.
  (useGetEnabledModels as jest.Mock).mockReturnValue({
    data: {
      enabled_models: {
        OpenAI: {
          [SUPPORTED_MODEL]: true,
          ...Object.fromEntries(DEPRECATED_MODELS.map((name) => [name, false])),
        },
      },
    },
    isLoading: false,
    isFetching: false,
  });
};

const baseProps: BaseInputProps & ModelInputComponentType = {
  id: "test-model-input",
  value: [],
  disabled: false,
  handleOnNewValue: jest.fn(),
  options: [],
  placeholder: "Setup Provider",
  nodeId: "test-node-id",
  nodeClass: {
    template: {
      model: {
        model_type: "language",
        type: "",
        required: false,
        list: false,
        show: false,
        readonly: false,
      },
    },
    description: "",
    display_name: "",
    documentation: "",
  },
  handleNodeClass: jest.fn(),
  editNode: false,
};

/** The props the Agent node passes once the backend has refreshed its template. */
const propsForSavedModel = (name: string) => {
  const saved = savedModel(name);
  return {
    ...baseProps,
    value: [saved],
    // The backend lists enabled models and re-adds the saved one, tagged.
    options: [
      savedModel(SUPPORTED_MODEL),
      { ...saved, metadata: { ...saved.metadata, not_enabled_locally: true } },
    ],
  };
};

const renderPicker = (props: BaseInputProps & ModelInputComponentType) => {
  const queryClient = new QueryClient({
    defaultOptions: {
      queries: { retry: false },
      mutations: { retry: false },
    },
  });
  return render(
    <QueryClientProvider client={queryClient}>
      <ModelInputComponent {...props} />
    </QueryClientProvider>,
  );
};

describe("ModelInputComponent — saved model that lfx flags deprecated", () => {
  beforeEach(() => {
    jest.clearAllMocks();
    mockCatalog();
  });

  it.each(DEPRECATED_MODELS)(
    "keeps a saved %s selected instead of replacing it",
    (name) => {
      const handleOnNewValue = jest.fn();

      renderPicker({ ...propsForSavedModel(name), handleOnNewValue });

      expect(handleOnNewValue).not.toHaveBeenCalled();
      const trigger = screen.getByRole("combobox");
      expect(trigger).toHaveTextContent(name);
      expect(trigger).not.toHaveTextContent(SUPPORTED_MODEL);
    },
  );

  it("marks the saved model deprecated and shows a retirement notice", () => {
    renderPicker(propsForSavedModel("gpt-3.5-turbo"));

    const marker = screen.getByTestId(`${baseProps.id}-deprecated`);
    expect(marker).toHaveTextContent("Deprecated");
    expect(marker).toHaveAttribute(
      "title",
      expect.stringContaining("deprecated"),
    );

    const notice = screen.getByTestId(`${baseProps.id}-deprecated-notice`);
    expect(notice).toHaveTextContent("Migration required: gpt-3.5-turbo");
    expect(notice).toHaveTextContent(
      "Select and test a supported replacement. The saved model has not been changed.",
    );

    // Nothing can be configured or turned on for a deprecated model, and it is
    // not a restriction either.
    expect(
      screen.queryByTestId(`${baseProps.id}-configure`),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId(`${baseProps.id}-unavailable`),
    ).not.toBeInTheDocument();
  });

  it("lists the saved deprecated model with a badge but offers no other deprecated model", async () => {
    const user = userEvent.setup();
    renderPicker(propsForSavedModel("gpt-3.5-turbo"));

    await user.click(screen.getByRole("combobox"));

    const savedOption = screen.getByTestId("OpenAI-gpt-3.5-turbo-option");
    expect(
      within(savedOption).getByTestId("gpt-3.5-turbo-deprecated-badge"),
    ).toBeInTheDocument();
    expect(
      screen.getByTestId(`OpenAI-${SUPPORTED_MODEL}-option`),
    ).toBeInTheDocument();
    expect(
      screen.queryByTestId("OpenAI-gpt-4-turbo-preview-option"),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId("OpenAI-gpt-4.5-preview-option"),
    ).not.toBeInTheDocument();
  });

  it("keeps a legacy JSON-in-name saved deprecated model selected and marked", () => {
    const handleOnNewValue = jest.fn();
    // A doubly-encoded value from the Assistant flow_update pipeline: the
    // model list sits in `name` and the outer provider is "Unknown".
    const legacySaved: ModelOption = {
      name: JSON.stringify([savedModel("gpt-3.5-turbo")]),
      icon: "Bot",
      provider: "Unknown",
      metadata: {},
    };

    renderPicker({
      ...baseProps,
      value: [legacySaved],
      options: [savedModel(SUPPORTED_MODEL)],
      handleOnNewValue,
    });

    expect(handleOnNewValue).not.toHaveBeenCalled();
    const trigger = screen.getByRole("combobox");
    expect(trigger).toHaveTextContent("gpt-3.5-turbo");
    expect(trigger).not.toHaveTextContent(SUPPORTED_MODEL);
    expect(
      screen.getByTestId(`${baseProps.id}-deprecated`),
    ).toBeInTheDocument();
  });

  it("keeps a legacy JSON-in-name saved deprecated model whose outer provider is set", () => {
    const handleOnNewValue = jest.fn();
    const legacySaved: ModelOption = {
      name: JSON.stringify([savedModel("gpt-3.5-turbo")]),
      icon: "OpenAI",
      provider: "OpenAI",
      metadata: {},
    };

    renderPicker({
      ...baseProps,
      value: [legacySaved],
      options: [savedModel(SUPPORTED_MODEL)],
      handleOnNewValue,
    });

    expect(handleOnNewValue).not.toHaveBeenCalled();
    expect(screen.getByRole("combobox")).toHaveTextContent("gpt-3.5-turbo");
    expect(
      screen.getByTestId(`${baseProps.id}-deprecated`),
    ).toBeInTheDocument();
  });

  it("shows no deprecation marker or notice for a supported model", () => {
    const saved = savedModel(SUPPORTED_MODEL);
    renderPicker({ ...baseProps, value: [saved], options: [saved] });

    expect(screen.getByRole("combobox")).toHaveTextContent(SUPPORTED_MODEL);
    expect(
      screen.queryByTestId(`${baseProps.id}-deprecated`),
    ).not.toBeInTheDocument();
    expect(
      screen.queryByTestId(`${baseProps.id}-deprecated-notice`),
    ).not.toBeInTheDocument();
  });
});
