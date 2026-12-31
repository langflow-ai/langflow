import { ChevronDown } from "lucide-react";
import { useCallback, useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { Textarea } from "@/components/ui/textarea";
import { useGetDeploymentLlms } from "@/controllers/API/queries/deployments/use-get-deployment-llms";
import { cn } from "@/utils/utils";
import { useDeploymentStepper } from "../contexts/deployment-stepper-context";
import { useErrorAlert } from "../hooks/use-error-alert";

const TYPE_OPTIONS = [
  {
    type: "agent" as const,
    label: "Agent",
    description: "Conversational agent with chat interface and tool calling",
    icon: "MessageSquare",
    iconBg: "border-accent-pink-foreground/20 bg-accent-pink-foreground/20",
  },
];

export default function StepType() {
  const {
    deploymentType,
    setDeploymentType,
    deploymentName,
    setDeploymentName,
    hasDeploymentNameFormatError,
    deploymentDescription,
    setDeploymentDescription,
    selectedLlm,
    setSelectedLlm,
    selectedInstance,
    isFlyProvider,
    isEditMode,
    flyRegion,
    setFlyRegion,
  } = useDeploymentStepper();

  const { t } = useTranslation();
  const showErrorAlert = useErrorAlert();

  const providerId = selectedInstance?.id ?? "";
  const {
    data: llmData,
    isLoading: llmsLoading,
    error: llmsError,
  } = useGetDeploymentLlms(
    { providerId },
    { enabled: !!providerId && !isFlyProvider },
  );
  const PREFERRED_MODEL = "groq/openai/gpt-oss-120b";
  const llmModels = (() => {
    const raw = llmData?.provider_data?.models ?? [];
    const hasPreferred = raw.some((m) => m.model_name === PREFERRED_MODEL);
    const models = hasPreferred
      ? raw
      : [{ model_name: PREFERRED_MODEL }, ...raw];
    return models.sort((a, b) => {
      if (a.model_name === PREFERRED_MODEL) return -1;
      if (b.model_name === PREFERRED_MODEL) return 1;
      return 0;
    });
  })();

  useEffect(() => {
    if (llmsError) {
      showErrorAlert(t("errors.failedToLoadModels"), llmsError);
    }
  }, [llmsError, showErrorAlert]);

  const [showScrollHint, setShowScrollHint] = useState(true);
  const contentRef = useCallback((node: HTMLDivElement | null) => {
    if (!node) return;
    // Find the actual scrollable viewport inside Radix SelectContent
    const viewport = node.querySelector("[data-radix-select-viewport]") ?? node;
    const checkScroll = () => {
      const isAtBottom =
        viewport.scrollHeight - viewport.scrollTop - viewport.clientHeight < 8;
      setShowScrollHint(!isAtBottom);
    };
    viewport.addEventListener("scroll", checkScroll);
    // Initial check after items render
    requestAnimationFrame(checkScroll);
  }, []);

  return (
    <div className="flex w-full flex-col gap-6 overflow-y-auto py-3">
      <h2 className="text-lg font-semibold">
        {isFlyProvider
          ? t("deployments.flyDetailsTitle")
          : t("deployments.deploymentType")}
      </h2>

      {/* Fly.io serves the flows over an API; there is no agent type to pick. */}
      <div className={cn("flex flex-col gap-3", isFlyProvider && "hidden")}>
        <span className="text-sm font-medium">
          {t("deployments.chooseType")}{" "}
          <span className="text-destructive" aria-hidden="true">
            *
          </span>
        </span>
        <div
          className="grid grid-cols-2 gap-3"
          role="radiogroup"
          aria-label={t("deployments.ariaDeploymentType")}
          aria-required="true"
        >
          {TYPE_OPTIONS.map((option) => (
            <label
              key={option.type}
              data-testid={`deployment-type-${option.type}`}
              className={cn(
                "flex cursor-pointer items-start gap-3 rounded-lg border bg-muted p-3 text-left transition-colors",
                deploymentType === option.type
                  ? "border-2 border-foreground"
                  : "border-border hover:border-muted-foreground",
              )}
            >
              <input
                type="radio"
                name="deployment-type"
                value={option.type}
                checked={deploymentType === option.type}
                onChange={() => setDeploymentType(option.type)}
                className="sr-only"
              />
              <div
                className={cn(
                  "flex h-10 w-10 flex-shrink-0 items-center justify-center rounded-lg border p-2",
                  option.iconBg,
                )}
              >
                <ForwardedIconComponent
                  name={option.icon}
                  className="h-5 w-5"
                />
              </div>
              <div className="flex flex-col">
                <span className="text-sm font-medium">
                  {t("deployments.agentTypeLabel")}
                </span>
                <p className="text-xs text-muted-foreground">
                  {t("deployments.agentTypeDescription")}
                </p>
              </div>
            </label>
          ))}
        </div>
      </div>

      <div className="flex flex-col">
        <label htmlFor="deployment-name" className="pb-2 text-sm font-medium">
          {t("deployments.labelName")}{" "}
          <span className="text-destructive" aria-hidden="true">
            *
          </span>
        </label>
        <Input
          id="deployment-name"
          placeholder={t("deployments.placeholderSalesBot")}
          className={cn(
            "bg-muted",
            hasDeploymentNameFormatError &&
              "border-destructive focus-visible:ring-0",
          )}
          value={deploymentName}
          onChange={(e) => setDeploymentName(e.target.value)}
          aria-invalid={hasDeploymentNameFormatError}
          aria-required="true"
        />
        {hasDeploymentNameFormatError && (
          <span className="mt-1 text-xs text-destructive">
            {t("deployments.nameRequired")}
          </span>
        )}
      </div>

      {!isFlyProvider && (
        <div className="flex flex-col">
          <label
            htmlFor="deployment-model"
            className="pb-2 text-sm font-medium"
          >
            {t("deployments.labelModel")}{" "}
            <span className="text-destructive" aria-hidden="true">
              *
            </span>
          </label>
          <Select
            value={selectedLlm}
            onValueChange={setSelectedLlm}
            onOpenChange={(open) => open && setShowScrollHint(true)}
          >
            <SelectTrigger
              id="deployment-model"
              aria-required="true"
              className="bg-muted focus-visible:ring-0 focus-visible:ring-offset-0 focus-visible:border-foreground"
            >
              <SelectValue
                placeholder={
                  llmsLoading
                    ? t("deployments.loadingModels")
                    : t("deployments.selectModel")
                }
              />
            </SelectTrigger>
            <SelectContent
              side="bottom"
              className="relative max-h-60 overflow-y-auto"
              ref={contentRef}
            >
              {!llmsLoading && llmModels.length === 0 && (
                <SelectItem value="__empty__" disabled>
                  {t("deployments.noModelsForEnvironment")}
                </SelectItem>
              )}
              {llmModels.map((model) => (
                <SelectItem key={model.model_name} value={model.model_name}>
                  {model.model_name}
                </SelectItem>
              ))}
              {llmModels.length > 0 && (
                <div
                  className={cn(
                    "pointer-events-none sticky -bottom-1 flex justify-center bg-gradient-to-t from-popover from-0% pb-1 pt-2 transition-opacity duration-200",
                    showScrollHint ? "opacity-100" : "opacity-0",
                  )}
                >
                  <ChevronDown className="h-4 w-4 animate-bounce text-muted-foreground" />
                </div>
              )}
            </SelectContent>
          </Select>
        </div>
      )}

      <div className="flex flex-col">
        <label
          htmlFor="deployment-description"
          className="pb-2 text-sm font-medium"
        >
          {t("deployments.descriptionLabel")}
        </label>
        <Textarea
          id="deployment-description"
          placeholder={t("deployments.placeholderAgentPurpose")}
          rows={3}
          className="resize-none bg-muted placeholder:text-placeholder-foreground"
          value={deploymentDescription}
          onChange={(e) => setDeploymentDescription(e.target.value)}
        />
      </div>

      {isFlyProvider && !isEditMode && (
        <div className="flex flex-col">
          <label
            htmlFor="deployment-fly-region"
            className="pb-2 text-sm font-medium"
          >
            {t("deployments.flyRegionLabel")}
          </label>
          <Input
            id="deployment-fly-region"
            placeholder="iad"
            className="bg-muted"
            value={flyRegion}
            onChange={(e) => setFlyRegion(e.target.value)}
            maxLength={8}
            autoCapitalize="none"
            autoCorrect="off"
            spellCheck={false}
            aria-describedby="deployment-fly-region-hint"
          />
          <p
            id="deployment-fly-region-hint"
            className="pt-2 text-xs text-muted-foreground"
          >
            {t("deployments.flyRegionHint")}{" "}
            <a
              href="https://fly.io/docs/reference/regions/"
              target="_blank"
              rel="noopener noreferrer"
              className="underline"
            >
              {t("deployments.flyRegionList")}
            </a>
          </p>
        </div>
      )}

      {isFlyProvider && (
        <p className="text-xs text-muted-foreground">
          {t("deployments.flyAvailabilityNote")}
        </p>
      )}
    </div>
  );
}
