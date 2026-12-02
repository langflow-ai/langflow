/* Hallmark · component-scope · existing design tokens · P4 H4 E4 S5 R5 V4 */
import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Link } from "react-router-dom";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import {
  Select,
  SelectContent,
  SelectItem,
  SelectTrigger,
  SelectValue,
} from "@/components/ui/select";
import { useCreateInstructionsFlow } from "@/controllers/API/queries/folders/use-create-instructions-flow";
import { useGetProjectFlowOutputsQuery } from "@/controllers/API/queries/folders/use-get-project-flow-outputs";
import type {
  CompactionBinding,
  ContextBinding,
  FlowContract,
  FlowOutputChoice,
} from "@/pages/MainPage/entities";
import {
  bindingOf,
  outputKey,
  sameBindingDefinition,
  validCompactionThreshold,
  validFlowTimeout,
} from "../flow-binding";
import { FlowBindingDependencies } from "./flow-binding-dependencies";

/** Translation keys for each binding kind the contract names. Unknown kinds read as instructions. */
const COPY = {
  permission: {
    title: "permissionFromFlow",
    choose: "choosePermissionFlow",
    create: "createPermissionFlow",
    creating: "creatingPermissionFlow",
    failed: "createPermissionFailed",
    baseline: "permissionBaselineHelp",
    empty: "noPermissionOutputs",
    open: "openPermissionFlow",
    version: "permissionBindingVersionHelp",
    reset: "useFormValue",
    unavailable: "bindingUnavailableHelp",
  },
  context: {
    title: "contextFromFlow",
    choose: "chooseContextFlow",
    create: "createContextFlow",
    creating: "creatingContextFlow",
    failed: "createContextFailed",
    baseline: "contextBaselineHelp",
    empty: "noContextOutputs",
    open: "openContextFlow",
    version: "contextBindingVersionHelp",
    reset: "useFormValue",
    unavailable: "bindingUnavailableHelp",
  },
  compaction: {
    title: "compactionFromFlow",
    choose: "chooseCompactionFlow",
    create: "createCompactionFlow",
    creating: "creatingCompactionFlow",
    failed: "createCompactionFailed",
    baseline: "compactionBaselineHelp",
    empty: "noCompactionOutputs",
    open: "openCompactionFlow",
    version: "compactionBindingVersionHelp",
    reset: "useFormValue",
    unavailable: "bindingUnavailableHelp",
  },
  instructions: {
    title: "instructionsFromFlow",
    choose: "chooseInstructionsFlow",
    create: "createInstructionsFlow",
    creating: "creatingInstructionsFlow",
    failed: "createInstructionsFailed",
    baseline: "instructionsBaselineHelp",
    empty: "noInstructionOutputs",
    open: "openInstructionsFlow",
    version: "bindingVersionHelp",
    reset: "useFormValue",
    unavailable: "bindingUnavailableHelp",
  },
  loop: {
    title: "loopFromFlow",
    choose: "chooseLoopFlow",
    create: "createLoopFlow",
    creating: "creatingLoopFlow",
    failed: "createLoopFailed",
    baseline: "loopBaselineHelp",
    empty: "noLoopOutputs",
    open: "openLoopFlow",
    version: "loopBindingVersionHelp",
    reset: "useBuiltInLoop",
    unavailable: "loopBindingUnavailableHelp",
  },
};

export function HarnessFlowPicker({
  projectId,
  fieldName,
  contract,
  agentId,
  value,
  disabled,
  onChange,
  initialValue = "",
  initialConfig,
}: {
  projectId: string;
  fieldName: string;
  contract?: FlowContract;
  agentId?: string;
  value?: ContextBinding | CompactionBinding;
  disabled: boolean;
  initialValue?: string;
  initialConfig?: Record<string, unknown>;
  onChange: (value: ContextBinding | CompactionBinding | undefined) => void;
}) {
  const { t } = useTranslation();
  const options = contract?.binding;
  const kind =
    options?.kind && Object.hasOwn(COPY, options.kind)
      ? (options.kind as keyof typeof COPY)
      : "instructions";
  const isCompaction = options?.defaults.trigger_tokens !== undefined;
  const timed = options?.defaults.timeout_seconds !== undefined;
  const timeout =
    value?.timeout_seconds ?? options?.defaults.timeout_seconds ?? NaN;
  const threshold = value
    ? ((value as CompactionBinding).trigger_tokens ??
      options?.defaults.trigger_tokens ??
      NaN)
    : Number(
        initialConfig?.compaction_trigger_tokens ??
          options?.defaults.trigger_tokens,
      );
  const copy = COPY[kind];
  const createFlow = useCreateInstructionsFlow();
  const [creating, setCreating] = useState(false);
  const [creationError, setCreationError] = useState(false);
  const [createdId, setCreatedId] = useState<string>();
  const [choosing, setChoosing] = useState(false);
  const generation = useRef(0);
  useEffect(() => {
    generation.current += 1;
    setCreating(false);
    setCreationError(false);
    setCreatedId(undefined);
    return () => {
      generation.current += 1;
    };
  }, [projectId, fieldName, agentId]);
  const expanded = !!value || choosing;
  const { data, isLoading, isError, refetch } = useGetProjectFlowOutputsQuery(
    { projectId, fieldName },
    { enabled: expanded },
  );
  disabled = disabled || creating;
  const choices = (data ?? []).filter((choice) => choice.flow_id !== agentId);
  const selected =
    value && choices.find((choice) => outputKey(choice) === outputKey(value));
  const bind = (choice: FlowOutputChoice) =>
    onChange({
      ...bindingOf(choice),
      ...(timed ? { timeout_seconds: timeout } : {}),
      ...(isCompaction ? { trigger_tokens: threshold } : {}),
    });
  if (!expanded)
    return (
      <Button
        ignoreTitleCase
        className="h-auto self-start px-0 py-1 text-xs text-muted-foreground hover:text-foreground"
        variant="link"
        size="sm"
        disabled={disabled || !agentId}
        onClick={() => setChoosing(true)}
      >
        {t("harness.useFlowInstead")}
      </Button>
    );
  return (
    <div
      className="flex min-w-0 flex-col gap-4 rounded-xl bg-muted/40 p-4"
      data-testid={`${kind}-flow-picker`}
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <p className="text-sm font-medium">{t(`harness.${copy.title}`)}</p>
        <Button
          ignoreTitleCase
          variant="ghost"
          size="sm"
          disabled={disabled}
          onClick={() => {
            onChange(undefined);
            setChoosing(false);
          }}
        >
          {t(`harness.${copy.reset}`)}
        </Button>
      </div>
      <div className="flex flex-wrap items-center gap-2">
        <Button
          ignoreTitleCase
          variant="outline"
          size="sm"
          disabled={disabled || !agentId}
          onClick={async () => {
            const requestGeneration = generation.current;
            setCreating(true);
            setCreationError(false);
            try {
              const flow = initialConfig
                ? await createFlow(
                    projectId,
                    fieldName,
                    initialValue,
                    initialConfig,
                  )
                : await createFlow(projectId, fieldName, initialValue);
              if (requestGeneration !== generation.current) return;
              setCreatedId(flow.id);
              // Creation already succeeded. A picker refresh failure must not invite duplicate retries.
              const refreshed = await refetch().catch(() => undefined);
              if (requestGeneration !== generation.current) return;
              const outputs = refreshed?.data?.filter(
                (choice) => choice.flow_id === flow.id,
              );
              if (outputs?.length === 1) bind(outputs[0]);
            } catch {
              if (requestGeneration === generation.current)
                setCreationError(true);
            } finally {
              if (requestGeneration === generation.current) setCreating(false);
            }
          }}
        >
          {t(`harness.${creating ? copy.creating : copy.create}`)}
        </Button>
        <span className="text-xs text-muted-foreground">
          {t(`harness.${copy.baseline}`)}
        </span>
      </div>
      {creationError && (
        <p role="alert" className="text-sm text-destructive">
          {t(`harness.${copy.failed}`)}
        </p>
      )}
      {createdId && (
        <p role="status" className="text-sm text-muted-foreground">
          {t("harness.instructionsFlowCreated")}
          {value && value.flow_id !== createdId && (
            <Link
              className="ml-1 underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
              to={`/flow/${createdId}?harnessField=${encodeURIComponent(fieldName)}`}
            >
              {t("harness.openCreatedInstructionsFlow")}
            </Link>
          )}
        </p>
      )}
      {isError ? (
        <div role="alert" className="flex flex-wrap items-center gap-2 text-sm">
          <span>{t("harness.outputsLoadFailed")}</span>
          <Button
            ignoreTitleCase
            variant="outline"
            size="sm"
            disabled={disabled}
            onClick={() => void refetch()}
          >
            {t("harness.retryFlows")}
          </Button>
        </div>
      ) : (
        <>
          <Select
            value={value ? outputKey(value) : ""}
            disabled={disabled || isLoading || !choices.length}
            onValueChange={(key) => {
              const choice = choices.find(
                (choice) => outputKey(choice) === key,
              );
              if (choice) bind(choice);
            }}
          >
            <SelectTrigger
              className="h-auto min-h-8 w-full min-w-0 [&>span]:min-w-0 [&>span]:flex-1 [&>span]:text-left [&>svg]:shrink-0"
              aria-label={t(`harness.${copy.choose}`)}
            >
              <SelectValue
                placeholder={t(
                  isLoading ? "harness.loadingFlows" : `harness.${copy.choose}`,
                )}
              />
            </SelectTrigger>
            <SelectContent className="max-w-[calc(100vw-2rem)]">
              {value && !selected && (
                <SelectItem value={outputKey(value)} disabled>
                  {t("harness.boundFlowUnavailable")}
                </SelectItem>
              )}
              {choices.map((choice) => (
                <SelectItem key={outputKey(choice)} value={outputKey(choice)}>
                  <span className="block min-w-0">
                    <span className="block truncate">{choice.flow_name}</span>
                    <span className="block whitespace-normal break-words text-xs text-muted-foreground">
                      {choice.display_name}
                    </span>
                  </span>
                </SelectItem>
              ))}
            </SelectContent>
          </Select>
          {!isLoading && !choices.length && (
            <p className="text-sm text-muted-foreground">
              {t(`harness.${copy.empty}`)}
            </p>
          )}
          {!isLoading && value && !selected && (
            <p role="status" className="text-sm text-muted-foreground">
              {t(`harness.${copy.unavailable}`)}
            </p>
          )}
          {value && selected && !sameBindingDefinition(value, selected) && (
            <div
              className="flex flex-wrap items-center gap-2 text-sm"
              role="status"
            >
              <span>{t("harness.bindingChanged")}</span>
              <Button
                ignoreTitleCase
                size="sm"
                variant="outline"
                disabled={disabled}
                onClick={() => bind(selected)}
              >
                {t("harness.updateBinding")}
              </Button>
            </div>
          )}
        </>
      )}
      {value && (
        <FlowBindingDependencies
          dependencies={
            selected ? (selected.dependencies ?? []) : value.dependencies
          }
          reviewed={selected ? (value.dependencies ?? []) : undefined}
        />
      )}
      {isCompaction && value && (
        <div className="flex flex-col gap-1.5">
          <label
            htmlFor={`compaction-threshold-${projectId}`}
            className="text-xs font-medium"
          >
            {t("harness.compactionThreshold")}
          </label>
          <Input
            id={`compaction-threshold-${projectId}`}
            type="number"
            min={1}
            max={10_000_000}
            step={1}
            className="h-9 w-36"
            value={Number.isFinite(threshold) ? threshold : ""}
            disabled={disabled}
            aria-invalid={!validCompactionThreshold(threshold)}
            aria-describedby={`compaction-threshold-help-${projectId}`}
            onChange={(event) =>
              onChange({
                ...value,
                trigger_tokens: event.currentTarget.valueAsNumber,
              })
            }
          />
          <p
            id={`compaction-threshold-help-${projectId}`}
            className="text-xs text-muted-foreground"
          >
            {t("harness.compactionThresholdHelp")}
          </p>
          {!validCompactionThreshold(threshold) && (
            <p role="alert" className="text-sm text-destructive">
              {t("harness.compactionThresholdInvalid")}
            </p>
          )}
        </div>
      )}
      {timed && value && (
        <div className="flex flex-col gap-1.5">
          <label
            htmlFor={`${kind}-timeout-${projectId}`}
            className="text-xs font-medium"
          >
            {t("harness.contextTimeout")}
          </label>
          <Input
            id={`${kind}-timeout-${projectId}`}
            type="number"
            min={0}
            max={300}
            step="any"
            className="h-9 w-28"
            value={Number.isFinite(timeout) ? timeout : ""}
            disabled={disabled}
            aria-invalid={!validFlowTimeout(timeout)}
            aria-describedby={`${kind}-timeout-help-${projectId}`}
            onChange={(event) =>
              onChange({
                ...value,
                timeout_seconds: event.currentTarget.valueAsNumber,
              })
            }
          />
          <p
            id={`${kind}-timeout-help-${projectId}`}
            className="text-xs text-muted-foreground"
          >
            {t(`harness.${kind}TimeoutHelp`)}
          </p>
          {!validFlowTimeout(timeout) && (
            <p role="alert" className="text-sm text-destructive">
              {t("harness.contextTimeoutInvalid")}
            </p>
          )}
        </div>
      )}
      {(value || createdId) && (
        <Link
          className="self-start text-sm underline underline-offset-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-ring"
          to={`/flow/${value?.flow_id ?? createdId}?harnessField=${encodeURIComponent(fieldName)}`}
        >
          {t(`harness.${copy.open}`)}
        </Link>
      )}
      <p className="text-xs text-muted-foreground">
        {t(`harness.${copy.version}`)}
      </p>
    </div>
  );
}

export const InstructionsFlowPicker = HarnessFlowPicker;
