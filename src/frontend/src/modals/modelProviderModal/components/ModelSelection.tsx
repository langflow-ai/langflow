import { Fragment, useEffect, useId, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { Switch } from "@/components/ui/switch";
import { isModelEnabledForType } from "@/controllers/API/helpers/enabled-model-policy";
import { isAccessRefusal } from "@/controllers/API/helpers/get-axios-error-message";
import type { ProviderScopeParams } from "@/controllers/API/helpers/provider-scope";
import { useGetEnabledModels } from "@/controllers/API/queries/models/use-get-enabled-models";

import { Model } from "@/modals/modelProviderModal/components/types";
import type { ModelType, ModelTypeFilter } from "@/types/models";
import { cn } from "@/utils/utils";
import {
  deploymentKindsOfFilter,
  kindsOfFilter,
  modelsOfFilter,
} from "../helpers/view-kinds";

/** Providers where the callable model id is a user-chosen deployment name. */
const CUSTOM_DEPLOYMENT_PROVIDERS = new Set(["Azure AI Foundry"]);

/**
 * Providers that render their own useful UI when no catalog models exist.
 * Custom deployments and Ollama serve only language and embedding models, so
 * a decision-only view gets the generic empty state instead; OpenRouter's
 * decision view offers its own add-a-model-ID control.
 */
export const hasProviderOwnedEmptyState = (
  providerName: string | undefined,
  modelType: ModelTypeFilter,
): boolean =>
  (providerName === "OpenRouter" && modelType === "decision") ||
  (!!providerName &&
    deploymentKindsOfFilter(modelType).length > 0 &&
    (CUSTOM_DEPLOYMENT_PROVIDERS.has(providerName) ||
      providerName.toLowerCase() === "ollama"));

export interface ModelProviderSelectionProps extends ProviderScopeParams {
  availableModels: Model[];
  onModelToggle: (
    modelName: string,
    enabled: boolean,
    modelType: ModelType,
  ) => void;
  modelType: ModelTypeFilter;
  providerName?: string;
  isEnabledModel?: boolean;
  /** True when the provider's model list is discovered from its endpoint
   *  after credentials are configured (backend ``live_discovery`` flag). */
  liveDiscovery?: boolean;
  /** True when the provider's credentials are already configured. */
  isConfigured?: boolean;
}

interface ModelRowProps {
  model: Model;
  modelType: ModelType;
  enabled: boolean;
  onToggle: (modelName: string, enabled: boolean, modelType: ModelType) => void;
  testIdPrefix: string;
  isEnabledModel?: boolean;
  /** When true (modelType === "all" view), show the "embedding" tag on
   *  embedding models. In dedicated embedding sections the tag is redundant. */
  showEmbeddingTag?: boolean;
}

/** Tag descriptor consumed by ModelRow. */
interface CapabilityTag {
  /** Stable identifier (used in test ids and as React key). */
  id: string;
  /** Short label shown inside the Badge. */
  label: string;
}

/** Stable left-to-right ordering for the capability badges. */
const TAG_ORDER: Array<CapabilityTag["id"]> = [
  "voice-assistant",
  "embedding",
  "tool",
  "reasoning",
  "vision",
  "search",
  "preview",
];

const buildCapabilityTags = (
  model: Model,
  showEmbeddingTag: boolean,
  t: (key: string, options?: { defaultValue: string }) => string,
): CapabilityTag[] => {
  const metadata = (model.metadata ?? {}) as Record<string, unknown>;
  const isEmbedding = metadata.model_type === "embeddings";
  const tags: Record<string, CapabilityTag> = {};

  if (showEmbeddingTag && isEmbedding) {
    tags.embedding = {
      id: "embedding",
      label: t("modelProviders.tag.embedding", { defaultValue: "embedding" }),
    };
  }
  if (metadata.voice_assistant === true) {
    tags["voice-assistant"] = {
      id: "voice-assistant",
      label: t("modelProviders.tag.voiceAssistant", {
        defaultValue: "voice assistant",
      }),
    };
  }
  if (metadata.tool_calling === true) {
    tags.tool = {
      id: "tool",
      label: t("modelProviders.tag.tool", { defaultValue: "tool" }),
    };
  }
  if (metadata.reasoning === true) {
    tags.reasoning = {
      id: "reasoning",
      label: t("modelProviders.tag.reasoning", { defaultValue: "reasoning" }),
    };
  }
  if (metadata.vision === true) {
    tags.vision = {
      id: "vision",
      label: t("modelProviders.tag.vision", { defaultValue: "vision" }),
    };
  }
  if (metadata.search === true) {
    tags.search = {
      id: "search",
      label: t("modelProviders.tag.search", { defaultValue: "search" }),
    };
  }
  if (metadata.preview === true) {
    tags.preview = {
      id: "preview",
      label: t("modelProviders.tag.preview", { defaultValue: "preview" }),
    };
  }

  return TAG_ORDER.map((id) => tags[id]).filter((tag): tag is CapabilityTag =>
    Boolean(tag),
  );
};

/** Single row displaying a model with its toggle switch */
const ModelRow = ({
  onToggle,
  model,
  modelType,
  enabled,
  testIdPrefix,
  isEnabledModel,
  showEmbeddingTag,
}: ModelRowProps) => {
  const { t } = useTranslation();
  const tags = buildCapabilityTags(model, !!showEmbeddingTag, t);
  const name = { modelName: model.model_name };

  return (
    <div className="flex flex-row items-center justify-between h-[24px]">
      <div className="flex flex-row items-center gap-2">
        <ForwardedIconComponent
          name={model.metadata?.icon || "Bot"}
          className={cn("w-5 h-5", { grayscale: !isEnabledModel })}
        />
        <span
          className={cn("text-sm", {
            "text-muted-foreground": !isEnabledModel,
          })}
        >
          {model.model_name}
        </span>
        {tags.map((tag) => (
          <Badge
            key={tag.id}
            variant="secondaryStatic"
            size="tag"
            data-testid={`${testIdPrefix}-tag-${tag.id}-${model.model_name}`}
          >
            {tag.label}
          </Badge>
        ))}
        {model.metadata?.deprecated ? (
          <Badge
            variant="secondaryStatic"
            size="tag"
            data-testid={`${testIdPrefix}-deprecated-${model.model_name}`}
          >
            {t("modelProvider.deprecated")}
          </Badge>
        ) : null}
      </div>
      {isEnabledModel && (
        <Switch
          checked={enabled}
          disabled={
            model.metadata?.deprecated === true ||
            model.metadata?.not_supported === true
          }
          onCheckedChange={(checked) =>
            onToggle(model.model_name, checked, modelType)
          }
          data-testid={`${testIdPrefix}-toggle-${model.model_name}`}
          aria-label={
            modelType === "decision"
              ? enabled
                ? t("modelProvider.disableDecisionModel", name)
                : t("modelProvider.enableDecisionModel", name)
              : enabled
                ? t("modelProvider.disableModel", name)
                : t("modelProvider.enableModel", name)
          }
          stopPropagation
        />
      )}
    </div>
  );
};

/**
 * Displays lists of language, embedding, decision and voice models with toggle switches.
 * Allows users to enable/disable individual models for a provider.
 */
const ModelSelection = ({
  modelType = "llm",
  availableModels,
  onModelToggle,
  providerName,
  isEnabledModel,
  liveDiscovery,
  isConfigured,
  flowId,
  projectId,
}: ModelProviderSelectionProps) => {
  const { t } = useTranslation();
  const sectionIdPrefix = useId();
  // Static keys, so the translation check can see each one.
  const sectionTitles: Record<ModelType, string> = {
    llm: t("modelProviders.languageModels"),
    embeddings: t("modelProviders.embeddingModels"),
    decision: t("modelProviders.decisionModels"),
    voice: t("modelProviders.voiceModels"),
  };
  const {
    data: enabledModelsData,
    isSuccess: isEnabledModelsSuccess,
    isFetching: isEnabledModelsFetching,
    isFetchedAfterMount: isEnabledModelsFetchedAfterMount,
    fetchStatus: enabledModelsFetchStatus,
    isError: isEnabledModelsError,
    error: enabledModelsError,
    refetch: refetchEnabledModels,
  } = useGetEnabledModels({ flowId, projectId, purpose: "configure" });
  const [modelQuery, setModelQuery] = useState<string>("");
  const [showDeprecated, setShowDeprecated] = useState<boolean>(false);
  const [collapsedSections, setCollapsedSections] = useState<
    Partial<Record<ModelType, boolean>>
  >({});
  const canUseEnabledModels =
    !!enabledModelsData &&
    isEnabledModelsSuccess &&
    !isEnabledModelsFetching &&
    isEnabledModelsFetchedAfterMount &&
    enabledModelsFetchStatus === "idle";

  // Start each provider with an unfiltered catalog and expanded model sections.
  useEffect(() => {
    setModelQuery("");
    setShowDeprecated(false);
    setCollapsedSections({});
  }, [providerName]);

  const isModelEnabled = (
    modelName: string,
    selectedModelType: ModelType,
  ): boolean => {
    if (
      !canUseEnabledModels ||
      !providerName ||
      !enabledModelsData.enabled_models
    ) {
      return false;
    }

    return isModelEnabledForType(
      enabledModelsData,
      providerName,
      modelName,
      selectedModelType,
    );
  };

  const visibleKinds = kindsOfFilter(modelType);
  // OpenRouter model IDs are added only from the decision view, so a chat ID
  // typed elsewhere is never saved as a decision model.
  const addsOpenRouterDecisions =
    providerName === "OpenRouter" && modelType === "decision";
  const visibleDeploymentTypes = useMemo(
    () =>
      addsOpenRouterDecisions
        ? kindsOfFilter(modelType)
        : deploymentKindsOfFilter(modelType),
    [addsOpenRouterDecisions, modelType],
  );
  const supportsCustomDeployments =
    !!providerName &&
    (CUSTOM_DEPLOYMENT_PROVIDERS.has(providerName) ||
      addsOpenRouterDecisions) &&
    visibleDeploymentTypes.length > 0;

  // Merge enabled free-text deployments; typed API wins, legacy customs default to llm.
  const modelsWithCustomDeployments = useMemo(() => {
    if (!canUseEnabledModels) {
      return [];
    }
    if (!supportsCustomDeployments || !providerName) {
      return availableModels;
    }

    const flatEnabledForProvider =
      enabledModelsData?.enabled_models?.[providerName] ?? {};
    const typedEnabledForProvider =
      enabledModelsData?.enabled_models_by_type?.[providerName];
    const knownNames = new Set(
      availableModels.map((model) => model.model_name),
    );
    const knownTypedNames = new Set(
      availableModels.map(
        (model) =>
          `${model.metadata?.model_type ?? "llm"}\0${model.model_name}`,
      ),
    );
    const customModels: Model[] = [];

    if (typedEnabledForProvider !== undefined) {
      for (const deploymentType of visibleDeploymentTypes) {
        for (const [name, enabled] of Object.entries(
          typedEnabledForProvider[deploymentType] ?? {},
        )) {
          if (!enabled || knownTypedNames.has(`${deploymentType}\0${name}`)) {
            continue;
          }
          customModels.push({
            model_name: name,
            metadata: {
              model_type: deploymentType,
              icon: addsOpenRouterDecisions ? "OpenRouter" : "Azure",
            },
          });
        }
      }
    } else if (visibleDeploymentTypes.includes("llm")) {
      for (const [name, enabled] of Object.entries(flatEnabledForProvider)) {
        if (!enabled || knownNames.has(name)) continue;
        customModels.push({
          model_name: name,
          metadata: {
            model_type: "llm",
            icon: "Azure",
          },
        });
      }
    }
    return customModels.length > 0
      ? [...availableModels, ...customModels]
      : availableModels;
  }, [
    availableModels,
    canUseEnabledModels,
    enabledModelsData?.enabled_models,
    enabledModelsData?.enabled_models_by_type,
    providerName,
    supportsCustomDeployments,
    visibleDeploymentTypes,
  ]);

  const trimmedModelQuery = modelQuery.trim();
  const trimmedModelQueryLower = trimmedModelQuery.toLowerCase();

  const matchesModelQuery = (model: Model): boolean =>
    trimmedModelQueryLower.length === 0 ||
    model.model_name.toLowerCase().includes(trimmedModelQueryLower);

  const listedModels = useMemo(
    () => modelsOfFilter(modelsWithCustomDeployments, modelType),
    [modelsWithCustomDeployments, modelType],
  );
  const matchingModels = useMemo(
    () => listedModels.filter(matchesModelQuery),
    [listedModels, trimmedModelQueryLower],
  );

  const addableDeploymentTypes =
    canUseEnabledModels &&
    supportsCustomDeployments &&
    isEnabledModel &&
    trimmedModelQuery.length > 0
      ? visibleDeploymentTypes.filter(
          (deploymentType) =>
            !modelsWithCustomDeployments.some(
              (model) =>
                model.metadata?.model_type === deploymentType &&
                model.model_name.toLowerCase() === trimmedModelQueryLower,
            ),
        )
      : [];
  const canAddCustomDeployment = addableDeploymentTypes.length > 0;

  const partitionDeprecated = (models: Model[]): [Model[], Model[]] => {
    const active: Model[] = [];
    const deprecated: Model[] = [];
    for (const model of models) {
      if (model.metadata?.deprecated) {
        deprecated.push(model);
      } else {
        active.push(model);
      }
    }
    return [active, deprecated];
  };

  const renderModelRow = (model: Model, selectedModelType: ModelType) => (
    <ModelRow
      key={model.model_name}
      model={model}
      modelType={selectedModelType}
      enabled={isModelEnabled(model.model_name, selectedModelType)}
      onToggle={onModelToggle}
      testIdPrefix={selectedModelType}
      isEnabledModel={isEnabledModel}
      showEmbeddingTag={modelType === "all"}
    />
  );

  const renderModelSection = (
    title: string,
    models: Model[],
    selectedModelType: ModelType,
  ) => {
    if (models.length === 0) return null;
    const [activeModels, deprecatedModels] = partitionDeprecated(models);
    // A named group tells the same model's switches apart across sections:
    // gpt-6-luna is both a language and a decision model.
    const headingId = `${sectionIdPrefix}-${selectedModelType}`;
    return (
      <details
        key={`${providerName}-${selectedModelType}`}
        className="group/models"
        data-testid={`${selectedModelType}-models-section`}
        role="group"
        aria-labelledby={headingId}
        open={!collapsedSections[selectedModelType]}
        onToggle={(event) => {
          const isCollapsed = !event.currentTarget.open;
          setCollapsedSections((previous) =>
            !!previous[selectedModelType] === isCollapsed
              ? previous
              : { ...previous, [selectedModelType]: isCollapsed },
          );
        }}
      >
        <summary
          className="flex cursor-pointer list-none items-center justify-between gap-2 rounded-sm text-[13px] font-semibold text-muted-foreground focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring [&::-webkit-details-marker]:hidden"
          data-testid={`${selectedModelType}-models-summary`}
        >
          <span id={headingId}>{title}</span>
          <ForwardedIconComponent
            name="ChevronDown"
            ariaHidden
            className="h-4 w-4 shrink-0 transition-transform group-open/models:rotate-180"
          />
        </summary>
        <div className="flex flex-col gap-2 pt-4">
          {activeModels.map((model) =>
            renderModelRow(model, selectedModelType),
          )}
        </div>
        {deprecatedModels.length > 0 && (
          <details
            className="pt-3"
            data-testid={`${selectedModelType}-deprecated-disclosure`}
            open={showDeprecated}
            onToggle={(event) =>
              setShowDeprecated(
                (event.currentTarget as HTMLDetailsElement).open,
              )
            }
          >
            <summary
              className="text-xs font-medium text-muted-foreground hover:text-foreground cursor-pointer select-none"
              data-testid={`${selectedModelType}-deprecated-summary`}
            >
              {deprecatedModels.length === 1
                ? t("modelProviders.showDeprecatedSingular", {
                    defaultValue: "Show 1 deprecated model",
                  })
                : t("modelProviders.showDeprecated", {
                    count: deprecatedModels.length,
                    defaultValue: "Show {{count}} deprecated models",
                  })}
            </summary>
            <div className="flex flex-col gap-2 pt-3">
              {deprecatedModels.map((model) =>
                renderModelRow(model, selectedModelType),
              )}
            </div>
          </details>
        )}
      </details>
    );
  };

  const providerOwnsEmptyState = hasProviderOwnedEmptyState(
    providerName,
    modelType,
  );
  const isOllama =
    providerOwnsEmptyState && providerName?.toLowerCase() === "ollama";
  // Live-discovery providers have nothing to list until credentials are
  // configured; show a configure-credentials hint instead of the generic
  // "no models" state. Ollama keeps its own specialized empty state, and a
  // decision view the generic one: discovery finds only chat and embedding
  // models.
  const awaitsCredentialDiscovery =
    !!liveDiscovery &&
    !isConfigured &&
    !isOllama &&
    (modelType !== "decision" || addsOpenRouterDecisions);
  // Use the unfiltered list for the empty-state check so an
  // ollama-no-models warning still fires when the search field happens to be
  // populated.
  const noModelsAvailable = listedModels.length === 0;

  const noModelsMatchQuery =
    !noModelsAvailable &&
    trimmedModelQueryLower.length > 0 &&
    matchingModels.length === 0;

  const showSearchInput = supportsCustomDeployments || !noModelsAvailable;

  const searchInputLabel = addsOpenRouterDecisions
    ? t("modelProviders.searchOrAddModel", {
        defaultValue: "Search or add a model ID…",
      })
    : supportsCustomDeployments
      ? t("modelProviders.searchOrAddDeployment", {
          defaultValue: "Search or add a deployment name…",
        })
      : t("modelProviders.searchModels", {
          defaultValue: "Search models…",
        });

  // A refusal won't change on retry: this user can't read the policy.
  const isAccessError = isAccessRefusal(enabledModelsError);

  if (!canUseEnabledModels) {
    return (
      <div
        data-testid="model-provider-selection"
        className="flex flex-col gap-3"
      >
        {isEnabledModelsError && isAccessError ? (
          <div role="alert">{t("modelProviders.errorNoAccess")}</div>
        ) : isEnabledModelsError ? (
          <div role="alert" className="flex flex-col items-start gap-3">
            <span>{t("modelProviders.errorUnexpected")}</span>
            <Button
              type="button"
              variant="outline"
              size="sm"
              aria-label={t("modelProviders.retryLoadingModels")}
              onClick={() => void refetchEnabledModels()}
            >
              {t("common.retry")}
            </Button>
          </div>
        ) : (
          <div role="status" aria-live="polite">
            {t("modelInput.loadingModels")}
          </div>
        )}
      </div>
    );
  }

  return (
    <div data-testid="model-provider-selection" className="flex flex-col gap-6">
      {supportsCustomDeployments ? (
        <p
          className="text-xs text-muted-foreground leading-relaxed"
          data-testid="custom-deployment-hint"
        >
          {addsOpenRouterDecisions
            ? t("modelProviders.openRouterModelHint", {
                defaultValue:
                  "Choose a listed model or enter an OpenRouter decision model ID. OpenRouter determines which requests the model supports.",
              })
            : t("modelProviders.customDeploymentHint", {
                defaultValue:
                  "Use your Azure AI Foundry deployment names from the portal (not catalog model IDs). Search or type a name to add one.",
              })}
        </p>
      ) : null}
      {showSearchInput && (
        <Input
          icon="Search"
          value={modelQuery}
          onChange={(event) => setModelQuery(event.target.value)}
          placeholder={searchInputLabel}
          aria-label={searchInputLabel}
          data-testid="model-search-input"
        />
      )}
      {canAddCustomDeployment ? (
        <div className="flex flex-col gap-2">
          {addableDeploymentTypes.map((deploymentType) => (
            <Button
              key={deploymentType}
              type="button"
              variant="outline"
              size="sm"
              className="w-full justify-start"
              data-testid={
                modelType === "all"
                  ? `add-custom-${deploymentType}-deployment-button`
                  : "add-custom-deployment-button"
              }
              onClick={() => {
                onModelToggle(trimmedModelQuery, true, deploymentType);
                setModelQuery("");
              }}
            >
              <ForwardedIconComponent name="Plus" className="mr-2 h-4 w-4" />
              {addsOpenRouterDecisions
                ? t("modelProviders.addDecisionModel", {
                    name: trimmedModelQuery,
                    defaultValue: 'Add decision model "{{name}}"',
                  })
                : modelType === "all"
                  ? deploymentType === "llm"
                    ? t("modelProviders.addLanguageDeployment", {
                        name: trimmedModelQuery,
                        defaultValue:
                          'Add deployment "{{name}}" as language model',
                      })
                    : t("modelProviders.addEmbeddingDeployment", {
                        name: trimmedModelQuery,
                        defaultValue:
                          'Add deployment "{{name}}" as embedding model',
                      })
                  : t("modelProviders.addDeployment", {
                      name: trimmedModelQuery,
                      defaultValue: 'Add deployment "{{name}}"',
                    })}
            </Button>
          ))}
        </div>
      ) : null}
      {noModelsMatchQuery && !canAddCustomDeployment ? (
        <div
          className="text-muted-foreground px-1 py-2 text-sm"
          data-testid="model-search-empty"
        >
          {t("modelProviders.noModelsMatch", {
            defaultValue: "No models match your search.",
          })}
        </div>
      ) : null}
      {isOllama && noModelsAvailable ? (
        <div className="flex flex-col items-center justify-center p-8 text-center border border-dashed rounded-lg bg-muted/30">
          <ForwardedIconComponent
            name="Info"
            className="w-10 h-10 mb-4 text-muted-foreground"
          />
          <h3 className="mb-2 text-sm font-semibold text-foreground">
            {t("modelProviders.noModelsAvailable")}
          </h3>
          <p className="max-w-[300px] text-xs text-muted-foreground leading-relaxed">
            {modelType === "llm"
              ? t("modelProviders.ollamaNoModelsLlm")
              : modelType === "embeddings"
                ? t("modelProviders.ollamaNoModelsEmbeddings")
                : t("modelProviders.ollamaNoModelsAll")}
          </p>
          <a
            href="https://ollama.com/library"
            target="_blank"
            rel="noreferrer"
            className="mt-6 text-xs font-medium text-primary underline underline-offset-4 hover:opacity-80 transition-opacity"
          >
            {t("modelProviders.checkOllamaLibrary")}
          </a>
        </div>
      ) : awaitsCredentialDiscovery && noModelsAvailable ? (
        <div
          className="flex flex-col items-center justify-center p-8 text-center border border-dashed rounded-lg bg-muted/30"
          data-testid="live-discovery-empty-state"
        >
          <ForwardedIconComponent
            name="Info"
            className="w-10 h-10 mb-4 text-muted-foreground"
          />
          <h3 className="mb-2 text-sm font-semibold text-foreground">
            {t("modelProviders.liveDiscoveryTitle", {
              defaultValue: "No models yet",
            })}
          </h3>
          <p className="max-w-[300px] text-xs text-muted-foreground leading-relaxed">
            {t("modelProviders.liveDiscoveryHint", {
              provider: providerName,
              defaultValue:
                "{{provider}} models are discovered from your account once credentials are configured. Save your credentials above to load the available models.",
            })}
          </p>
        </div>
      ) : (
        visibleKinds.map((kind) => (
          <Fragment key={kind}>
            {renderModelSection(
              sectionTitles[kind],
              matchingModels.filter(
                (model) => model.metadata?.model_type === kind,
              ),
              kind,
            )}
          </Fragment>
        ))
      )}
    </div>
  );
};

export default ModelSelection;
