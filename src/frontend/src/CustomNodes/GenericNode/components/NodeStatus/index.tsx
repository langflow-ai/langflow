import { useEffect, useMemo, useRef, useState } from "react";
import { useHotkeys } from "react-hotkeys-hook";
import { useTranslation } from "react-i18next";
import { useShallow } from "zustand/react/shallow";
import { getBranchSkip } from "@/CustomNodes/helpers/get-branch-skip";
import { getSpecificClassFromBuildStatus } from "@/CustomNodes/helpers/get-class-from-build-status";
import { mutateTemplate } from "@/CustomNodes/helpers/mutate-template";
import useIconStatus from "@/CustomNodes/hooks/use-icons-status";
import useUpdateValidationStatus from "@/CustomNodes/hooks/use-update-validation-status";
import useValidationStatusString from "@/CustomNodes/hooks/use-validation-status-string";
import ShadTooltip from "@/components/common/shadTooltipComponent";
import { TriggerNodeStatus } from "@/components/core/triggers/TriggerNodeBadge";
import { Button } from "@/components/ui/button";
import { ICON_STROKE_WIDTH } from "@/constants/constants";
import { BuildStatus } from "@/constants/enums";
import {
  useIsFlowReadOnly,
  usePermissions,
} from "@/contexts/permissionsContext";
import { usePostTemplateValue } from "@/controllers/API/queries/nodes/use-post-template-value";
import { ENABLE_TRIGGERS } from "@/customization/feature-flags";
import { track } from "@/customization/utils/analytics";
import { customOpenNewTab } from "@/customization/utils/custom-open-new-tab";
import useAlertStore from "@/stores/alertStore";
import { useDarkStore } from "@/stores/darkStore";
import useFlowStore from "@/stores/flowStore";
import { useShortcutsStore } from "@/stores/shortcuts";
import { useUtilityStore } from "@/stores/utilityStore";
import type { VertexBuildTypeAPI } from "@/types/api";
import type { NodeDataType } from "@/types/flow";
import { formatTokenCount } from "@/utils/format-token-count";
import { findLastNode } from "@/utils/reactflowUtils";
import { isTriggerComponent } from "@/utils/trigger-component";
import { classNames, cn } from "@/utils/utils";
import IconComponent from "../../../../components/common/genericIconComponent";
import HumanInputNodeBadge, {
  useAwaitingHumanInput,
} from "../HumanInputNodeBadge";
import BuildStatusDisplay from "./components/build-status-display";
import { normalizeTimeString } from "./utils/format-run-time";

const POLLING_TIMEOUT = 21000;
const POLLING_INTERVAL = 3000;

export default function NodeStatus({
  nodeId,
  display_name,
  selected,
  setBorderColor,
  frozen,
  showNode,
  data,
  buildStatus,
  dismissAll,
  isOutdated,
  isUserEdited,
  isBreakingChange,
  getValidationStatus,
}: {
  nodeId: string;
  display_name?: string;
  selected?: boolean;
  setBorderColor: (color: string) => void;
  frozen?: boolean;
  showNode: boolean;
  data: NodeDataType;
  buildStatus: BuildStatus;
  dismissAll: boolean;
  isOutdated: boolean;
  isUserEdited: boolean;
  isBreakingChange: boolean;
  getValidationStatus: (data) => VertexBuildTypeAPI | null;
}) {
  const { t } = useTranslation();
  const nodeId_ = data.node?.flow?.data
    ? (findLastNode(data.node?.flow.data!)?.id ?? nodeId)
    : nodeId;
  const [validationString, setValidationString] = useState<string>("");
  const [validationStatus, setValidationStatus] =
    useState<VertexBuildTypeAPI | null>(null);
  const [isPolling, setIsPolling] = useState(false);
  const awaitingHumanInput = useAwaitingHumanInput(nodeId);

  const nodeAuth = Object.values(data.node?.template ?? {}).find(
    (value) => value.type === "auth",
  );

  const connectionLink = nodeAuth?.value;
  const apiKeyValue =
    (data.node?.template as Record<string, { value?: string }>)?.api_key
      ?.value ?? "";
  const isAuthenticated = nodeAuth?.value === "validated";

  const pollingInterval = useRef<NodeJS.Timeout | null>(null);
  const pollingTimeout = useRef<NodeJS.Timeout | null>(null);

  const conditionError = buildStatus === BuildStatus.ERROR;
  const conditionInactive = buildStatus === BuildStatus.INACTIVE;

  // A node on a branch that was not taken keeps its last build in flowPool,
  // so INACTIVE has to win over that stale result.
  const conditionSuccess =
    !conditionInactive &&
    (buildStatus === BuildStatus.BUILT ||
      (buildStatus !== BuildStatus.TO_BUILD && validationStatus?.valid));

  const showNodeStatus =
    conditionSuccess || conditionError || conditionInactive;

  const lastRunTime = useFlowStore(
    (state) => state.flowBuildStatus[nodeId_]?.timestamp,
  );
  // Selected from the store so renaming or rewiring the router updates the text.
  const branchComponent = useFlowStore((state) =>
    conditionInactive
      ? getBranchSkip(nodeId_, state.flowBuildStatus, state.nodes)?.component
      : undefined,
  );
  const branchOutputs = useFlowStore(
    useShallow(
      (state) =>
        (conditionInactive &&
          getBranchSkip(nodeId_, state.flowBuildStatus, state.nodes)
            ?.outputs) ||
        [],
    ),
  );
  const branchSkip = useMemo(
    () =>
      branchComponent === undefined
        ? null
        : { component: branchComponent, outputs: branchOutputs },
    [branchComponent, branchOutputs],
  );
  const iconStatus = useIconStatus(buildStatus);
  const buildFlow = useFlowStore((state) => state.buildFlow);
  const isBuilding = useFlowStore((state) => state.isBuilding);
  const setNode = useFlowStore((state) => state.setNode);
  const currentFlowId = useFlowStore((state) => state.currentFlow?.id);
  const isReadOnly = useIsFlowReadOnly(currentFlowId);
  const { can, isLoading: permissionsLoading } = usePermissions();
  const executeDenied =
    Boolean(currentFlowId) &&
    (permissionsLoading || !can(currentFlowId, "execute"));
  const version = useDarkStore((state) => state.version);
  const eventDeliveryConfig = useUtilityStore((state) => state.eventDelivery);
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const setFlowPool = useFlowStore((state) => state.setFlowPool);

  const postTemplateValue = usePostTemplateValue({
    parameterId: nodeAuth?.name ?? "auth",
    nodeId: nodeId,
    node: data.node,
  });

  // Start polling when connection is initiated
  const startPolling = () => {
    if (isReadOnly) return;
    stopPolling();
    setIsPolling(true);

    mutateTemplate(
      { validate: "" },
      data.id,
      data.node,
      (newNode) => {
        setNode(nodeId, (old) => ({
          ...old,
          data: { ...old.data, node: newNode },
        }));

        const updatedAuth = Object.values(newNode?.template ?? {}).find(
          (value): value is { type: string; value?: string } =>
            typeof value === "object" &&
            value !== null &&
            (value as { type?: string }).type === "auth",
        );
        const oauthUrl = updatedAuth?.value;

        if (
          oauthUrl &&
          typeof oauthUrl === "string" &&
          oauthUrl.startsWith("http")
        ) {
          customOpenNewTab(oauthUrl);
        }
      },
      postTemplateValue,
      setErrorData,
      nodeAuth?.name ?? "auth_link",
      () => {
        pollingInterval.current = setInterval(() => {
          mutateTemplate(
            { validate: data.node?.template?.auth?.value || "" },
            data.id,
            data.node,
            (newNode) => {
              setNode(nodeId, (old) => ({
                ...old,
                data: { ...old.data, node: newNode },
              }));
            },
            postTemplateValue,
            setErrorData,
            nodeAuth?.name ?? "auth_link",
            () => {},
            data.node.tool_mode,
          );
        }, POLLING_INTERVAL);

        pollingTimeout.current = setTimeout(() => {
          stopPolling();
        }, POLLING_TIMEOUT);
      },
      data.node.tool_mode,
    );
  };

  useEffect(() => {
    if (isAuthenticated) {
      stopPolling();
    }
  }, [isAuthenticated]);

  const handleDisconnect = () => {
    if (isReadOnly) return;
    setIsPolling(true);
    mutateTemplate(
      "disconnect",
      data.id,
      data.node,
      (newNode) => {
        setNode(nodeId, (old) => ({
          ...old,
          data: { ...old.data, node: newNode },
        }));
      },
      postTemplateValue,
      setErrorData,
      nodeAuth?.name ?? "auth_link",
      () => {
        setIsPolling(false);
      },
      data.node.tool_mode,
    );
  };

  const stopPolling = () => {
    setIsPolling(false);

    if (pollingInterval.current) clearInterval(pollingInterval.current);
    if (pollingTimeout.current) clearTimeout(pollingTimeout.current);
  };

  function handlePlayWShortcut() {
    if (
      executeDenied ||
      buildStatus === BuildStatus.BUILDING ||
      isBuilding ||
      !selected
    )
      return;
    setValidationStatus(null);
    buildFlow({
      stopNodeId: nodeId,
      eventDelivery: eventDeliveryConfig,
    });
  }

  const play = useShortcutsStore((state) => state.play);
  const flowPool = useFlowStore((state) => state.flowPool);
  useHotkeys(play, handlePlayWShortcut, { preventDefault: true });
  useValidationStatusString(validationStatus, setValidationString);
  useUpdateValidationStatus(
    nodeId_,
    flowPool,
    setValidationStatus,
    getValidationStatus,
  );

  const getBaseBorderClass = (selected) => {
    const className =
      selected && !isBuilding
        ? " border ring-[0.75px] ring-muted-foreground border-muted-foreground hover:shadow-node"
        : "border ring-[0.5px] hover:shadow-node ring-border";
    const frozenClass = selected ? "border-ring-frozen" : "border-frozen";
    const updateClass =
      isOutdated && !isUserEdited && !dismissAll && isBreakingChange
        ? "border-warning"
        : "";
    return cn(frozen ? frozenClass : className, updateClass);
  };

  const getNodeBorderClassName = (
    selected: boolean | undefined,
    buildStatus: BuildStatus | undefined,
    validationStatus: VertexBuildTypeAPI | null,
  ) => {
    const specificClassFromBuildStatus = getSpecificClassFromBuildStatus(
      buildStatus,
      validationStatus,
      isBuilding,
    );

    const baseBorderClass = getBaseBorderClass(selected);
    const names = classNames(baseBorderClass, specificClassFromBuildStatus);
    return names;
  };

  useEffect(() => {
    setBorderColor(
      getNodeBorderClassName(selected, buildStatus, validationStatus),
    );
  }, [
    selected,
    showNode,
    buildStatus,
    validationStatus,
    isOutdated,
    isUserEdited,
    frozen,
    dismissAll,
  ]);

  useEffect(() => {
    if (buildStatus === BuildStatus.BUILT && !isBuilding && !isReadOnly) {
      // Stamp the version a node was built with only when it changes: this
      // also runs when a past build's status is restored on open, and a
      // write that changes nothing would still mark the flow as edited.
      const current = useFlowStore.getState().getNode(nodeId);
      if (
        !current ||
        (current.data as NodeDataType).node?.lf_version === version
      ) {
        return;
      }
      setNode(
        nodeId,
        (old) => {
          return {
            ...old,
            data: {
              ...old.data,
              node: {
                ...old.data.node,
                lf_version: version,
              },
            },
          };
        },
        false,
        undefined,
        // Finishing a build is not an edit. Saving here makes merely running a
        // flow take the writer's turn, so a run with no edits could be refused.
        { autoSave: false },
      );
    }
  }, [buildStatus, isBuilding, isReadOnly, nodeId, setNode, version]);

  const [isHovered, setIsHovered] = useState(false);

  const stopBuilding = useFlowStore((state) => state.stopBuilding);

  const handleClickRun = () => {
    if (BuildStatus.BUILDING === buildStatus && isHovered) {
      stopBuilding();
      return;
    }
    if (executeDenied || buildStatus === BuildStatus.BUILDING || isBuilding)
      return;
    setFlowPool({});
    buildFlow({
      stopNodeId: nodeId,
      eventDelivery: eventDeliveryConfig,
    });
    track("Flow Build - Clicked", { stopNodeId: nodeId });
  };

  const iconName =
    BuildStatus.BUILDING === buildStatus
      ? isHovered
        ? "Square"
        : "Loader2"
      : "Play";

  const iconClasses = cn(
    "h-3.5 w-3.5 transition-all group-hover/node:opacity-100",
    isHovered ? "text-foreground" : "text-muted-foreground",
    BuildStatus.BUILDING === buildStatus &&
      (isHovered ? "text-status-red" : "animate-spin"),
  );

  const getTooltipContent = () => {
    if (BuildStatus.BUILDING === buildStatus && isHovered) {
      return t("node.stopBuild");
    }
    return t("node.runComponent");
  };

  const handleClickConnect = () => {
    if (isReadOnly || connectionLink === "error") return;
    if (isAuthenticated) {
      handleDisconnect();
    } else {
      startPolling();
    }
  };

  const getConnectionButtonClasses: (
    connectionLink: string,
    isAuthenticated: boolean,
    isPolling: boolean,
  ) => string = (
    connectionLink: string,
    isAuthenticated: boolean,
    isPolling: boolean,
  ): string => {
    return cn(
      "nodrag button-run-bg group relative h-4 w-4 p-0.5 rounded-sm border border-accent-amber-foreground transition-colors hover:bg-accent-amber",
      connectionLink === "error"
        ? "border-destructive text-destructive"
        : isAuthenticated && !isPolling
          ? "border-accent-emerald-foreground hover:border-accent-amber-foreground"
          : "",
      connectionLink === "" &&
        (!apiKeyValue || apiKeyValue === "COMPOSIO_API_KEY") &&
        "cursor-not-allowed opacity-50",
    );
  };

  const getConnectionIconClasses: (
    connectionLink: string,
    isAuthenticated: boolean,
    isPolling: boolean,
  ) => string = (
    connectionLink: string,
    isAuthenticated: boolean,
    isPolling: boolean,
  ): string => {
    return cn(
      "transition-opacity h-2.5 w-2.5",
      connectionLink === "error"
        ? "text-destructive"
        : isAuthenticated && !isPolling
          ? "text-accent-emerald-foreground"
          : "text-accent-amber-foreground",
      isPolling && "animate-spin",
      isAuthenticated && !isPolling ? "group-hover:opacity-0" : "",
    );
  };

  // A node dropped while the backend was unreachable is persisted with no
  // display_name; dereferencing it took the whole node tree down with it.
  const displayNameSlug = (display_name ?? "").toLowerCase();

  const getDataTestId = () => {
    if (isAuthenticated && !isPolling) {
      return `button_connected_${displayNameSlug}`;
    }
    if (connectionLink === "error") {
      return `button_error_${displayNameSlug}`;
    }
    return `button_disconnected_${displayNameSlug}`;
  };

  return (
    <div className="flex shrink-0 items-center gap-2">
      {(showNodeStatus || nodeAuth) && (
        <div className="flex items-center gap-2 self-center">
          {showNodeStatus && (
            <ShadTooltip
              styleClasses={cn(
                "border rounded-xl p-2",
                conditionSuccess
                  ? "bg-hard-zinc"
                  : "border-destructive bg-error-background",
              )}
              content={
                <BuildStatusDisplay
                  buildStatus={buildStatus}
                  validationStatus={validationStatus}
                  validationString={validationString}
                  lastRunTime={lastRunTime}
                  branchSkip={branchSkip}
                />
              }
              side="bottom"
            >
              <div className="cursor-help">
                {conditionSuccess && validationStatus?.data?.duration ? (
                  <div
                    className="flex items-center gap-1 rounded-sm px-1 font-mono text-xs text-accent-emerald-foreground transition-colors hover:bg-accent-emerald"
                    data-testid={`node_duration_` + displayNameSlug}
                  >
                    {validationStatus?.data?.token_usage && (
                      <span
                        className="flex items-center gap-1"
                        data-testid={`node-token-count-${displayNameSlug}`}
                      >
                        <IconComponent
                          name="Coins"
                          className="h-3 w-3 text-muted-foreground"
                          strokeWidth={ICON_STROKE_WIDTH}
                        />
                        <span>
                          {formatTokenCount(
                            validationStatus.data.token_usage.total_tokens,
                          )}
                        </span>
                        <span className="text-muted-foreground">|</span>
                      </span>
                    )}
                    <span>
                      {normalizeTimeString(validationStatus?.data?.duration)}
                    </span>
                  </div>
                ) : (
                  <div
                    data-testid={
                      `node_status_icon_` +
                      displayNameSlug +
                      `_` +
                      buildStatus?.toLowerCase()
                    }
                    className="flex items-center self-center"
                  >
                    {iconStatus}
                  </div>
                )}
              </div>
            </ShadTooltip>
          )}

          {nodeAuth && showNode && (
            <ShadTooltip content={nodeAuth.auth_tooltip || "Connect"}>
              <div>
                <Button
                  unstyled
                  disabled={
                    isReadOnly ||
                    (connectionLink === "" &&
                      (!apiKeyValue || apiKeyValue === "COMPOSIO_API_KEY")) ||
                    connectionLink === "error"
                  }
                  className={getConnectionButtonClasses(
                    connectionLink,
                    isAuthenticated,
                    isPolling,
                  )}
                  onClick={handleClickConnect}
                  data-testid={getDataTestId()}
                  aria-label={nodeAuth.auth_tooltip || "Connect"}
                >
                  <div className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2">
                    <IconComponent
                      name={
                        isPolling
                          ? "Loader2"
                          : isAuthenticated
                            ? "Link"
                            : "AlertTriangle"
                      }
                      className={getConnectionIconClasses(
                        connectionLink,
                        isAuthenticated,
                        isPolling,
                      )}
                      strokeWidth={ICON_STROKE_WIDTH}
                    />
                  </div>
                  <div className="absolute left-1/2 top-1/2 -translate-x-1/2 -translate-y-1/2">
                    <IconComponent
                      name={"Unlink"}
                      className={cn(
                        "h-2.5 w-2.5 text-accent-amber-foreground opacity-0 transition-opacity",
                        isAuthenticated && !isPolling
                          ? "group-hover:opacity-100"
                          : "",
                      )}
                      strokeWidth={ICON_STROKE_WIDTH}
                    />
                  </div>
                </Button>
              </div>
            </ShadTooltip>
          )}
        </div>
      )}
      {ENABLE_TRIGGERS &&
        showNode &&
        isTriggerComponent(data.node, data.type) && (
          <TriggerNodeStatus nodeId={nodeId} />
        )}
      {awaitingHumanInput ? (
        <HumanInputNodeBadge nodeId={nodeId} />
      ) : (
        showNode && (
          <ShadTooltip content={getTooltipContent()}>
            <div
              onMouseEnter={() => setIsHovered(true)}
              onMouseLeave={() => setIsHovered(false)}
              onClick={handleClickRun}
              className="-m-0.5"
            >
              <Button
                unstyled
                className="nodrag button-run-bg group disabled:cursor-not-allowed disabled:opacity-50"
                disabled={executeDenied && buildStatus !== BuildStatus.BUILDING}
                aria-label={getTooltipContent()}
              >
                <div data-testid={`button_run_` + displayNameSlug}>
                  <IconComponent
                    name={iconName}
                    className={iconClasses}
                    strokeWidth={ICON_STROKE_WIDTH}
                  />
                </div>
              </Button>
            </div>
          </ShadTooltip>
        )
      )}
    </div>
  );
}
