import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate } from "react-router-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import type { BaseInputProps } from "@/components/core/parameterRenderComponent/types";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Command, CommandItem, CommandList } from "@/components/ui/command";
import {
  Popover,
  PopoverContentWithoutPortal,
  PopoverTrigger,
} from "@/components/ui/popover";
import {
  DB_PROVIDER_OPTIONS,
  type DBProviderConfigValue,
  type DBProviderId,
  type DBProviderOption,
  getDBProviderConfig,
  getDBProviderOption,
  getDefaultDBProviderConfig,
  isDBProviderConfigured,
  isDBProviderSelectable,
  resolveUIBackendType,
  type StoredDBProviderId,
} from "@/constants/dbProviderConstants";
import { isSettledSuccessfulQuery } from "@/controllers/API/helpers/query-cache";
import {
  getGlobalVariablesQueryKey,
  useGetGlobalVariables,
} from "@/controllers/API/queries/variables";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { useUtilityStore } from "@/stores/utilityStore";
import type { GlobalVariable } from "@/types/global_variables";
import { cn } from "@/utils/utils";
import {
  focusCommandListOnOpen,
  refocusSelectedCommandItemOnNavigate,
} from "../../utils/focus-command-list-on-open";

export type DBProviderSelection = {
  // Wire keys stay snake_case to match the backend payload format.
  backend_type: StoredDBProviderId;
  backend_config: Record<string, DBProviderConfigValue>;
};

interface DBProviderInputProps {
  id: string;
  value: StoredDBProviderId;
  globalVariables: GlobalVariable[];
  disabled?: boolean;
  /** Accessible name for the combobox trigger (WCAG 4.1.2). */
  "aria-label"?: string;
  /**
   * Id of the canvas field's label element. Takes precedence over
   * `aria-label` when set, so the trigger is named by the field's own
   * visible label rather than a generic string.
   */
  ariaLabelledBy?: string;
  /** Id of the error text describing this field (aria-describedby, WCAG 3.3.1). */
  ariaDescribedBy?: string;
  /** Marks the combobox trigger invalid when the field failed validation. */
  ariaInvalid?: boolean;
  onValueChange: (
    backendType: StoredDBProviderId,
    backendConfig: Record<string, DBProviderConfigValue>,
  ) => void;
}

export default function DBProviderInputComponent({
  id,
  value,
  disabled,
  handleOnNewValue,
  ariaLabelledBy,
}: BaseInputProps<
  DBProviderSelection | StoredDBProviderId | null | undefined
>) {
  const queryClient = useQueryClient();
  const currentFlowId = useFlowsManagerStore((state) => state.currentFlowId);
  const globalVariablesQueryKey = useMemo(
    () => getGlobalVariablesQueryKey({ flowId: currentFlowId || undefined }),
    [currentFlowId],
  );
  const {
    data: globalVariables = [],
    isSuccess,
    isFetching,
    isError,
    fetchStatus,
  } = useGetGlobalVariables({
    flowId: currentFlowId || undefined,
    enabled: Boolean(currentFlowId),
  });
  const localVectorStoreAvailable = useUtilityStore(
    (state) => state.localVectorStoreAvailable,
  );
  const defaultVectorStoreBackend = useUtilityStore(
    (state) => state.defaultVectorStoreBackend,
  );
  const configuredVectorStoreBackends = useUtilityStore(
    (state) => state.configuredVectorStoreBackends,
  );
  const vectorStoreConfigLoaded = useUtilityStore(
    (state) => state.vectorStoreConfigLoaded,
  );
  const hasInitializedDefaultRef = useRef(false);

  const currentValue = useMemo(
    () =>
      normalizeDBProviderValue(
        value,
        globalVariables,
        localVectorStoreAvailable,
        defaultVectorStoreBackend,
        configuredVectorStoreBackends,
      ),
    [
      value,
      globalVariables,
      localVectorStoreAvailable,
      defaultVectorStoreBackend,
      configuredVectorStoreBackends,
    ],
  );
  const hasProviderValue =
    typeof value === "string" ||
    (typeof value === "object" && Boolean(value?.backend_type));

  useEffect(() => {
    if (hasProviderValue || hasInitializedDefaultRef.current) return;
    if (
      !vectorStoreConfigLoaded ||
      !currentFlowId ||
      !isSuccess ||
      isFetching ||
      isError ||
      fetchStatus !== "idle" ||
      !isSettledSuccessfulQuery(queryClient, globalVariablesQueryKey)
    )
      return;
    hasInitializedDefaultRef.current = true;
    handleOnNewValue({ value: currentValue });
  }, [
    currentFlowId,
    currentValue,
    fetchStatus,
    globalVariablesQueryKey,
    handleOnNewValue,
    hasProviderValue,
    isError,
    isFetching,
    isSuccess,
    queryClient,
    vectorStoreConfigLoaded,
  ]);

  return (
    <DBProviderInput
      id={id}
      value={currentValue.backend_type}
      globalVariables={globalVariables}
      disabled={disabled}
      ariaLabelledBy={ariaLabelledBy}
      onValueChange={(backendType, backendConfig) => {
        handleOnNewValue({
          value: {
            backend_type: backendType,
            backend_config: backendConfig,
          },
        });
      }}
    />
  );
}

export function DBProviderInput({
  id,
  value,
  globalVariables,
  disabled,
  "aria-label": ariaLabel,
  ariaLabelledBy,
  ariaDescribedBy,
  ariaInvalid,
  onValueChange,
}: DBProviderInputProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const refButton = useRef<HTMLButtonElement>(null);
  const [open, setOpen] = useState(false);

  const localVectorStoreAvailable = useUtilityStore(
    (state) => state.localVectorStoreAvailable,
  );
  const defaultVectorStoreBackend = useUtilityStore(
    (state) => state.defaultVectorStoreBackend,
  );
  const configuredVectorStoreBackends = useUtilityStore(
    (state) => state.configuredVectorStoreBackends,
  );

  const selectedProvider = getDBProviderOption(value);
  const selectedIsConfigured = isDBProviderConfigured(
    value,
    globalVariables,
    localVectorStoreAvailable,
    defaultVectorStoreBackend,
    configuredVectorStoreBackends,
  );

  const selectableOptions = useMemo(
    () =>
      DB_PROVIDER_OPTIONS.filter(
        // Local SQLite stores vectors on the serving box's own disk, which the
        // production profile refuses. Hide it there rather than offering a
        // choice the create endpoint always rejects with 422.
        (provider) => localVectorStoreAvailable || provider.id !== "sqlite",
      ).map((provider) => ({
        provider,
        selectable: isDBProviderSelectable(provider, defaultVectorStoreBackend),
        configured: isDBProviderSelectable(provider, defaultVectorStoreBackend)
          ? isDBProviderConfigured(
              provider.id as StoredDBProviderId,
              globalVariables,
              localVectorStoreAvailable,
              defaultVectorStoreBackend,
              configuredVectorStoreBackends,
            )
          : false,
      })),
    [
      globalVariables,
      localVectorStoreAvailable,
      defaultVectorStoreBackend,
      configuredVectorStoreBackends,
    ],
  );

  const handleSelect = (provider: DBProviderOption) => {
    if (!isDBProviderSelectable(provider, defaultVectorStoreBackend)) return;

    const backendType = provider.id as StoredDBProviderId;
    if (
      !isDBProviderConfigured(
        backendType,
        globalVariables,
        localVectorStoreAvailable,
        defaultVectorStoreBackend,
        configuredVectorStoreBackends,
      )
    )
      return;

    onValueChange(
      backendType,
      getDBProviderConfig(backendType, globalVariables),
    );
    setOpen(false);
  };

  const handleManageProviders = () => {
    setOpen(false);
    navigate("/settings/db-providers");
  };

  return (
    <Popover open={open} onOpenChange={setOpen}>
      <PopoverTrigger asChild>
        <Button
          id={id}
          disabled={disabled}
          variant="primary"
          size="xs"
          role="combobox"
          ref={refButton}
          aria-expanded={open}
          // aria-labelledby wins over aria-label when both are set, so only
          // one is ever emitted — otherwise the aria-label is dead weight.
          aria-label={!ariaLabelledBy ? ariaLabel : undefined}
          aria-labelledby={ariaLabelledBy}
          aria-describedby={ariaDescribedBy}
          aria-invalid={ariaInvalid || undefined}
          data-testid={id}
          className={cn(
            "dropdown-component-false-outline py-2",
            "focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-offset-2 w-full justify-between font-normal disabled:bg-muted disabled:text-muted-foreground",
          )}
        >
          <span
            className="flex w-full items-center gap-2 overflow-hidden"
            data-testid={`value-dropdown-${id}`}
          >
            <ForwardedIconComponent
              name={selectedProvider.icon}
              className="h-4 w-4 flex-shrink-0"
            />
            <div className="truncate">
              <div className="flex items-center gap-2 truncate">
                <span className="truncate">{selectedProvider.label}</span>
                {!selectedIsConfigured && (
                  <Badge
                    variant="secondaryStatic"
                    size="sq"
                    className="text-xs"
                  >
                    {t("settings.dbProviders.needsSetup")}
                  </Badge>
                )}
              </div>
            </div>
          </span>
          <ForwardedIconComponent
            name={disabled ? "Lock" : "ChevronsUpDown"}
            className={cn(
              "ml-2 h-4 w-4 shrink-0 text-foreground",
              disabled
                ? "text-placeholder-foreground hover:text-placeholder-foreground"
                : "hover:text-foreground",
            )}
          />
        </Button>
      </PopoverTrigger>
      <PopoverContentWithoutPortal
        side="bottom"
        avoidCollisions={true}
        onOpenAutoFocus={focusCommandListOnOpen}
        className="noflow nowheel nopan nodelete nodrag p-0"
        style={{ minWidth: refButton?.current?.clientWidth ?? "240px" }}
      >
        <Command
          label={t("knowledge.dbProviderLabel")}
          className="flex flex-col"
          defaultValue={selectedProvider.label}
          onKeyDown={refocusSelectedCommandItemOnNavigate}
        >
          <CommandList className="max-h-[300px] overflow-y-auto">
            {selectableOptions.map(({ provider, selectable, configured }) => (
              <DBProviderOptionItem
                key={provider.id}
                provider={provider}
                selectable={selectable}
                configured={configured}
                selected={provider.id === value}
                onSelect={() => handleSelect(provider)}
              />
            ))}
          </CommandList>
        </Command>
        <div className="flex flex-col border-t border-border bg-background">
          <Button
            className="w-full flex cursor-pointer items-center justify-start gap-2 truncate py-2 text-xs text-muted-foreground px-3 hover:bg-accent group focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring"
            unstyled
            data-testid="manage-db-providers"
            onClick={handleManageProviders}
          >
            <div className="flex items-center gap-2 pl-1 group-hover:text-primary">
              {t("settings.dbProviders.manage")}
              <ForwardedIconComponent
                name="Settings"
                className="w-4 h-4 text-muted-foreground group-hover:text-primary"
              />
            </div>
          </Button>
        </div>
      </PopoverContentWithoutPortal>
    </Popover>
  );
}

function DBProviderOptionItem({
  provider,
  selectable,
  configured,
  selected,
  onSelect,
}: {
  provider: DBProviderOption;
  selectable: boolean;
  configured: boolean;
  selected: boolean;
  onSelect: () => void;
}) {
  const { t } = useTranslation();
  const isComingSoon = !selectable;
  const isDisabled = isComingSoon || !configured;

  return (
    <CommandItem
      value={provider.label}
      disabled={isDisabled}
      onSelect={onSelect}
      className="w-full items-center rounded-none"
      data-testid={`${provider.id}-provider-option`}
    >
      <div className="flex w-full items-center gap-2">
        <ForwardedIconComponent
          name={provider.icon || "Database"}
          className={cn(
            "h-4 w-4 shrink-0 ml-2",
            isDisabled ? "text-muted-foreground" : "text-primary",
          )}
        />
        <div className="flex min-w-0 flex-1 flex-col">
          <div className="flex min-w-0 items-center gap-2">
            <span className="truncate text-[13px]">{provider.label}</span>
            {isComingSoon && (
              <Badge variant="secondaryStatic" size="sq" className="text-xs">
                {t("settings.dbProviders.comingSoon")}
              </Badge>
            )}
            {!isComingSoon && !configured && (
              <Badge variant="secondaryStatic" size="sq" className="text-xs">
                {t("settings.dbProviders.needsSetup")}
              </Badge>
            )}
          </div>
          <span className="truncate text-[11px] text-muted-foreground">
            {provider.description}
          </span>
        </div>
        <ForwardedIconComponent
          name="Check"
          className={cn(
            "h-4 w-4 shrink-0 text-primary",
            selected ? "opacity-100" : "opacity-0",
          )}
        />
      </div>
    </CommandItem>
  );
}

function normalizeDBProviderValue(
  value: DBProviderSelection | StoredDBProviderId | null | undefined,
  globalVariables: GlobalVariable[],
  localVectorStoreAvailable = true,
  defaultVectorStoreBackend?: string,
  configuredVectorStoreBackends: readonly string[] = [],
): DBProviderSelection {
  if (typeof value === "string") {
    const backendType = resolveUIBackendType(value, undefined);
    return {
      backend_type: backendType,
      backend_config: getDBProviderConfig(backendType, globalVariables),
    };
  }

  if (value?.backend_type) {
    const backendType = resolveUIBackendType(
      value.backend_type,
      value.backend_config as Record<string, unknown> | undefined,
    );
    return {
      backend_type: backendType,
      backend_config:
        value.backend_config ??
        getDBProviderConfig(backendType, globalVariables),
    };
  }

  const defaults = getDefaultDBProviderConfig(
    globalVariables,
    localVectorStoreAvailable,
    defaultVectorStoreBackend,
    configuredVectorStoreBackends,
  );
  return {
    backend_type: defaults.backendType,
    backend_config: defaults.backendConfig,
  };
}

export type ProviderValue = StoredDBProviderId;
export type DBProviderValue = DBProviderId;
