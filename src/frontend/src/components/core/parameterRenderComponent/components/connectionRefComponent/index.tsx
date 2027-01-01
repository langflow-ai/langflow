import { useQueryClient } from "@tanstack/react-query";
import { useId, useMemo, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { Badge } from "@/components/ui/badge";
import { Button } from "@/components/ui/button";
import { Command, CommandItem, CommandList } from "@/components/ui/command";
import {
  Popover,
  PopoverContentWithoutPortal,
  PopoverTrigger,
} from "@/components/ui/popover";
import { connectionsKeys } from "@/controllers/API/queries/connections/keys";
import type { ConnectionRead } from "@/controllers/API/queries/connections/types";
import { useGetConnections } from "@/controllers/API/queries/connections/use-get-connections";
import { useIntegrationAvailability } from "@/controllers/API/queries/connections/use-integration-availability";
import AddConnectionDialog from "@/pages/SettingsPage/pages/ConnectionsPage/components/AddConnectionDialog";
import useAlertStore from "@/stores/alertStore";
import useAuthStore from "@/stores/authStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { activeRequiredScopes } from "@/utils/connection-scopes";
import { cn } from "@/utils/utils";
import type { InputProps } from "../../types";
import {
  focusCommandListOnOpen,
  refocusSelectedCommandItemOnNavigate,
} from "../../utils/focus-command-list-on-open";
import {
  accountLabel,
  buildConnectionOptions,
  type ConnectionOption,
  shortScope,
} from "./helpers/connection-options";
import type { ConnectionRefComponentType } from "./types";

const STATUS_ICON: Record<string, string> = {
  ready: "CircleCheckBig",
  pending: "Clock",
  expired: "CircleAlert",
  revoked: "CircleOff",
  error: "CircleAlert",
};

/**
 * Picker for a `connection_ref` field: selects one managed connection for the
 * component's provider and stores its handle (for example `google/work`) in the
 * flow. The credential itself never reaches the browser; the server resolves
 * the handle to a short-lived credential when the flow runs.
 */
export default function ConnectionRefComponent({
  id,
  value,
  disabled,
  handleOnNewValue,
  placeholder,
  provider,
  requiredScopes = [],
  conditionalScopes,
  inputValues,
  identityKind,
  ownershipMode,
  ariaLabelledBy,
}: InputProps<string, ConnectionRefComponentType>) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const currentUserId = useAuthStore((state) => state.userData?.id);
  const isSuperuser = useAuthStore((state) =>
    Boolean(state.userData?.is_superuser),
  );
  const flowOwnerId = useFlowStore((state) => state.currentFlow?.user_id);
  const currentFlowId = useFlowsManagerStore((state) => state.currentFlowId);
  const ownerId = flowOwnerId ?? currentUserId;
  const [open, setOpen] = useState(false);
  const [dialogOpen, setDialogOpen] = useState(false);
  const triggerRef = useRef<HTMLButtonElement>(null);
  const inlineAddRef = useRef<HTMLButtonElement>(null);
  // Where focus goes when the dialog closes: the control that opened it, or
  // the picker when that control is gone (a usable connection now exists).
  const dialogOpenerRef = useRef<HTMLElement | null>(null);
  const restrictedId = useId();

  const { data, isLoading, isError, isSuccess, isFetching, refetch } =
    useGetConnections({ provider }, { enabled: Boolean(provider) });
  // The flow-scoped catalog the sidebar reads too: one cache entry for the
  // whole canvas, so the field knows its state without being opened and a
  // plugin ceiling scoped to the flow's workspace gives the palette's answer.
  const availability = useIntegrationAvailability(
    currentFlowId ? { flowId: currentFlowId } : undefined,
    { enabled: Boolean(provider) && !disabled },
  );
  const integrations = availability.query;
  // The ordinary catalog omits providers and actions denied by policy. A
  // provider's enabled flag means it already has a connection, so it cannot
  // gate creation of the first connection.
  const availableProvider = provider
    ? integrations.data?.providers.find(
        (item) => item.provider_id === provider && item.approved,
      )
    : undefined;
  const restrictedProvider =
    provider && !availableProvider
      ? availability.restricted.find((item) => item.provider_id === provider)
      : undefined;
  const isRestricted = integrations.isSuccess && Boolean(restrictedProvider);
  const canCreate = integrations.isSuccess && Boolean(availableProvider);
  const providerName =
    availableProvider?.display_name ||
    restrictedProvider?.display_name ||
    provider;

  // What the run will ask the resolver to cover: the field's required scopes
  // plus the conditional ones the node's current inputs switch on.
  const scopes = useMemo(
    () =>
      activeRequiredScopes(
        provider,
        requiredScopes,
        conditionalScopes,
        inputValues ?? {},
      ),
    [provider, requiredScopes, conditionalScopes, inputValues],
  );
  const options = useMemo(
    () =>
      buildConnectionOptions(
        data ?? [],
        scopes,
        identityKind,
        ownershipMode,
        ownerId,
      ),
    [data, scopes, identityKind, ownershipMode, ownerId],
  );
  const selectedHandle = typeof value === "string" ? value : "";
  const selected = options.find((option) => option.handle === selectedHandle);
  // A handle can outlive the connection it names: the flow may come from
  // another workspace, or the connection may have been deleted since. Only a
  // list that loaded can say so; while it loads, or after it failed, a missing
  // match means nothing.
  const isDangling = Boolean(selectedHandle) && isSuccess && !selected;
  // A connection the builder creates belongs to the builder, and only a
  // superuser can share one with the instance. When the field needs the flow
  // owner's connection on someone else's flow, or an instance connection from
  // a builder who cannot share one, a new connection could never fill it.
  const newConnectionCanFill =
    !(
      ownershipMode === "user" &&
      Boolean(flowOwnerId) &&
      flowOwnerId !== currentUserId
    ) && !(ownershipMode === "instance" && !isSuperuser);
  // The popover's Add connection is one open away; an empty field offers it
  // directly when a new connection would fit. Only once the list loaded:
  // while it loads, or after it failed, the builder may already have a
  // connection that fits.
  const showInlineAdd =
    !disabled &&
    canCreate &&
    newConnectionCanFill &&
    isSuccess &&
    !options.some((o) => o.usable);

  const openDialog = (opener: HTMLElement | null) => {
    dialogOpenerRef.current = opener;
    setOpen(false);
    setDialogOpen(true);
  };

  const select = (handle: string) => {
    handleOnNewValue({ value: handle });
    setOpen(false);
  };

  const onConnected = (connection: ConnectionRead) => {
    if (disabled || connection.provider_key !== provider) return;
    // Show the authorized row immediately while the shared dialog's query
    // invalidation refreshes the list in the background.
    queryClient.setQueryData<ConnectionRead[]>(
      connectionsKeys.list(provider),
      (current = []) => [
        ...current.filter((row) => row.id !== connection.id),
        connection,
      ],
    );
    const [option] = buildConnectionOptions(
      [connection],
      scopes,
      identityKind,
      ownershipMode,
      ownerId,
    );
    if (!option.usable) {
      setErrorData({
        title: t("connections.picker.createdUnavailable"),
        list: [connectionOptionReason(option, t) ?? ""],
      });
      return;
    }
    select(option.handle);
  };

  const triggerLabel =
    selectedHandle ||
    placeholder ||
    (provider
      ? t("connections.picker.selectProvider", { provider: providerName })
      : t("connections.picker.select"));

  return (
    <>
      <div className="flex w-full flex-col gap-1.5">
        <Popover open={open} onOpenChange={setOpen}>
          <PopoverTrigger asChild>
            <Button
              id={id}
              ref={triggerRef}
              disabled={disabled}
              variant="primary"
              size="xs"
              role="combobox"
              aria-expanded={open}
              aria-label={!ariaLabelledBy ? triggerLabel : undefined}
              aria-labelledby={ariaLabelledBy}
              aria-describedby={isRestricted ? restrictedId : undefined}
              data-testid={id}
              className={cn(
                "dropdown-component-false-outline py-2",
                "w-full justify-between font-normal focus-visible:ring-1 focus-visible:ring-ring focus-visible:ring-offset-2 disabled:bg-muted disabled:text-muted-foreground",
              )}
            >
              <span className="flex w-full items-center gap-2 overflow-hidden">
                {selected && (
                  <ForwardedIconComponent
                    name={
                      isUnavailableServiceNow(selected)
                        ? "CircleOff"
                        : (STATUS_ICON[selected.connection.status] ?? "Plug")
                    }
                    className={cn(
                      "h-4 w-4 flex-shrink-0",
                      selected.usable
                        ? "text-accent-emerald-foreground"
                        : "text-destructive",
                    )}
                  />
                )}
                {isDangling && (
                  <ForwardedIconComponent
                    name="CircleAlert"
                    className="h-4 w-4 flex-shrink-0 text-destructive"
                  />
                )}
                <span
                  className={cn(
                    "truncate",
                    !selectedHandle && "text-muted-foreground",
                  )}
                  data-testid={`value-connection-${id}`}
                  title={triggerLabel}
                >
                  {triggerLabel}
                </span>
                {isDangling && (
                  <Badge
                    variant="secondaryStatic"
                    size="sq"
                    className="shrink-0 whitespace-nowrap text-xs"
                  >
                    {t("connections.picker.notFound")}
                  </Badge>
                )}
              </span>
              <ForwardedIconComponent
                name={disabled ? "Lock" : "ChevronsUpDown"}
                className="ml-2 h-4 w-4 shrink-0 text-foreground"
              />
            </Button>
          </PopoverTrigger>

          <PopoverContentWithoutPortal
            side="bottom"
            avoidCollisions
            onOpenAutoFocus={focusCommandListOnOpen}
            onCloseAutoFocus={(event) => {
              if (dialogOpen) event.preventDefault();
            }}
            className="noflow nowheel nopan nodelete nodrag p-0"
            style={{ minWidth: triggerRef.current?.clientWidth ?? "260px" }}
          >
            <Command
              label={t("connections.title")}
              className="flex flex-col"
              onKeyDown={refocusSelectedCommandItemOnNavigate}
            >
              <CommandList className="max-h-[300px] overflow-y-auto">
                {isLoading && (
                  <div className="px-3 py-3 text-xs text-muted-foreground">
                    {t("connections.loading")}
                  </div>
                )}
                {isError && !isLoading && (
                  <div className="px-3 py-3 text-xs text-destructive">
                    {t("connections.picker.loadFailed")}
                  </div>
                )}
                {!isLoading && !isError && options.length === 0 && (
                  <div className="px-3 py-3 text-xs text-muted-foreground">
                    {provider
                      ? t("connections.picker.emptyProvider", {
                          provider: providerName,
                        })
                      : t("connections.picker.empty")}
                  </div>
                )}
                {options.map((option) => (
                  <ConnectionOptionItem
                    key={option.handle}
                    option={option}
                    selected={option.handle === selectedHandle}
                    onSelect={() => select(option.handle)}
                  />
                ))}
              </CommandList>
            </Command>

            <div className="flex items-center justify-between gap-2 border-t border-border bg-background px-3 py-2">
              <span className="truncate text-[11px] text-muted-foreground">
                {scopes.length
                  ? t("connections.picker.requires", {
                      scopes: scopes.map(shortScope).join(", "),
                    })
                  : t("connections.picker.noScopes")}
              </span>
              <div className="flex items-center gap-1">
                {selectedHandle && (
                  <Button
                    unstyled
                    className="px-1 text-xs text-muted-foreground hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring"
                    data-testid={`clear-connection-${id}`}
                    onClick={() => select("")}
                  >
                    {t("connections.picker.clear")}
                  </Button>
                )}
                <Button
                  unstyled
                  className="flex items-center gap-1 px-1 text-xs text-muted-foreground hover:text-primary focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-inset focus-visible:ring-ring"
                  data-testid={`refresh-connections-${id}`}
                  onClick={() => {
                    void refetch();
                    void integrations.refetch();
                  }}
                >
                  <ForwardedIconComponent
                    name="RefreshCcw"
                    className={cn("h-3 w-3", isFetching && "animate-spin")}
                  />
                  {t("connections.picker.refresh")}
                </Button>
              </div>
            </div>
            {provider && (
              <div className="flex flex-col gap-2 border-t border-border px-3 py-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={disabled || !canCreate}
                  onClick={() => openDialog(triggerRef.current)}
                  data-testid={`add-connection-${id}`}
                >
                  <ForwardedIconComponent name="Plus" className="h-3 w-3" />
                  {t("connections.add.title")}
                </Button>
                {integrations.isPending && (
                  <p className="text-xs text-muted-foreground">
                    {t("common.loading")}
                  </p>
                )}
                {(integrations.isError ||
                  (integrations.isSuccess && !availableProvider)) && (
                  <p className="text-xs text-muted-foreground">
                    {integrations.isError
                      ? t("connections.picker.providersLoadFailed")
                      : isRestricted
                        ? t("connections.picker.providerRestricted", {
                            provider: providerName,
                          })
                        : t("connections.picker.providerUnavailable")}
                  </p>
                )}
              </div>
            )}
          </PopoverContentWithoutPortal>
        </Popover>
        {showInlineAdd && (
          <Button
            ref={inlineAddRef}
            variant="outline"
            size="xs"
            className="w-full"
            onClick={() => openDialog(inlineAddRef.current)}
            // Every empty connection field shows the same name; the field's
            // label says which provider this one is for.
            aria-describedby={ariaLabelledBy}
            data-testid={`add-connection-inline-${id}`}
          >
            <ForwardedIconComponent name="Plus" className="h-3 w-3" />
            {t("connections.add.title")}
          </Button>
        )}
        {isRestricted && (
          <p
            id={restrictedId}
            className="text-xs text-muted-foreground"
            data-testid={`connection-restricted-${id}`}
          >
            {t("connections.picker.providerRestricted", {
              provider: providerName,
            })}
          </p>
        )}
      </div>
      {dialogOpen && availableProvider && (
        <AddConnectionDialog
          open={dialogOpen}
          providers={[availableProvider]}
          canCreateInstance={isSuperuser && ownershipMode !== "user"}
          providerScope={currentFlowId ? { flowId: currentFlowId } : undefined}
          deploymentContext={integrations.data?.deployment_context}
          onConnected={onConnected}
          onOpenChange={(next) => {
            setDialogOpen(next);
            if (!next) {
              requestAnimationFrame(() => {
                const opener = dialogOpenerRef.current;
                (opener?.isConnected ? opener : triggerRef.current)?.focus();
              });
            }
          }}
        />
      )}
    </>
  );
}

function isUnavailableServiceNow(option: ConnectionOption): boolean {
  return (
    option.connection.provider_key === "servicenow" &&
    option.unusableReason === "userOwnedRequired"
  );
}

function connectionOptionReason(
  option: ConnectionOption,
  t: ReturnType<typeof useTranslation>["t"],
): string | undefined {
  const { connection, unusableReason } = option;
  return unusableReason === "status"
    ? t(`connections.status.${connection.status}`)
    : unusableReason === "scopes"
      ? t("connections.picker.missingScopes", {
          scopes: option.missingScopes.map(shortScope).join(", "),
        })
      : unusableReason
        ? t(`connections.picker.${unusableReason}`)
        : undefined;
}

function ConnectionOptionItem({
  option,
  selected,
  onSelect,
}: {
  option: ConnectionOption;
  selected: boolean;
  onSelect: () => void;
}) {
  const { t } = useTranslation();
  const { connection, usable } = option;
  const unavailable = isUnavailableServiceNow(option);
  const reason = connectionOptionReason(option, t);
  return (
    <CommandItem
      value={option.handle}
      // An unusable connection stays selectable: the run then fails with a
      // typed error that names the fix, which beats an inert row.
      onSelect={onSelect}
      className="w-full items-center rounded-none"
      data-testid={`connection-option-${option.handle}`}
    >
      <div className="flex w-full items-center gap-2">
        <ForwardedIconComponent
          name={
            unavailable
              ? "CircleOff"
              : (STATUS_ICON[connection.status] ?? "Plug")
          }
          className={cn(
            "ml-2 h-4 w-4 shrink-0",
            usable ? "text-accent-emerald-foreground" : "text-muted-foreground",
          )}
        />
        <div className="flex min-w-0 flex-1 flex-col">
          <div className="flex min-w-0 items-center gap-2">
            <span
              className="truncate font-mono text-[13px]"
              title={option.handle}
            >
              {option.handle}
            </span>
            {!usable && (
              <Badge
                variant="secondaryStatic"
                size="sq"
                className="max-w-[50%] shrink-0 whitespace-nowrap text-xs"
                title={reason}
              >
                <span className="truncate">
                  {unavailable ? t("connections.status.unavailable") : reason}
                </span>
              </Badge>
            )}
          </div>
          <span className="truncate text-[11px] text-muted-foreground">
            {accountLabel(connection)}
          </span>
        </div>
        {selected && (
          <ForwardedIconComponent
            name="Check"
            className="mr-2 h-4 w-4 shrink-0 text-primary"
          />
        )}
      </div>
    </CommandItem>
  );
}
