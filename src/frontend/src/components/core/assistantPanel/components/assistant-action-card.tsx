import { Check, Copy, FilePlus, KeyRound, RotateCcw } from "lucide-react";
import { useEffect, useId, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { createApiKey } from "@/controllers/API";
import { isAgenticActionKind } from "@/controllers/API/queries/agentic/types";
import {
  type IPostAddFlow,
  usePostAddFlow,
} from "@/controllers/API/queries/flows/use-post-add-flow";
import { useCustomNavigate } from "@/customization/hooks/use-custom-navigate";
import { useCopyToClipboard } from "@/shared/hooks/use-copy-to-clipboard";
import useAlertStore from "@/stores/alertStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import type {
  AssistantActionProposal,
  AssistantActionStatus,
} from "../assistant-panel.types";
import { useAssistantRevert } from "../hooks/use-assistant-revert";

const DAY_MS = 24 * 60 * 60 * 1000;

interface AssistantActionCardProps {
  proposal: AssistantActionProposal;
  onResolve: (status: AssistantActionStatus) => void;
}

function asText(value: unknown): string {
  return typeof value === "string" ? value : "";
}

function asNumber(value: unknown): number {
  return typeof value === "number" ? value : 0;
}

function asTextList(value: unknown): string[] {
  return Array.isArray(value)
    ? value.filter((item): item is string => typeof item === "string")
    : [];
}

/**
 * An action the assistant proposed outside the open canvas. Nothing runs until
 * the person clicks: the click calls the REST API with their own session, so a
 * created API key is shown to the person once and never reaches the model.
 */
export function AssistantActionCard({
  proposal,
  onResolve,
}: AssistantActionCardProps) {
  const { t } = useTranslation();
  const titleId = useId();
  const navigate = useCustomNavigate();
  const setErrorData = useAlertStore((state) => state.setErrorData);
  const currentFlow = useFlowsManagerStore((state) => state.currentFlow);
  const { mutateAsync: addFlow } = usePostAddFlow();
  const { revert } = useAssistantRevert();
  const [isRunning, setIsRunning] = useState(false);
  const [createdFlowId, setCreatedFlowId] = useState<string | null>(null);
  const [createdKey, setCreatedKey] = useState<string | null>(null);
  const { copy, isCopied } = useCopyToClipboard();
  const resultRef = useRef<HTMLParagraphElement>(null);
  const acted = useRef(false);
  const { kind, status } = proposal;
  const payload = proposal.payload ?? {};
  const folderId = currentFlow?.folder_id ?? "";
  // Session history is shared across flows, so a restore card can outlive the flow it was made for.
  const isOtherFlow =
    kind === "restore_flow_version" &&
    asText(payload.flow_id) !== (currentFlow?.id ?? "");

  const content = {
    create_flow: {
      icon: FilePlus,
      title: t("assistant.action.createFlow.title", {
        name: asText(payload.name),
      }),
      detail: t("assistant.action.createFlow.detail", {
        count: asNumber(payload.node_count),
      }),
      note: asTextList(payload.node_types).length
        ? t("assistant.action.createFlow.components", {
            types: asTextList(payload.node_types).join(", "),
          })
        : "",
      button: t("assistant.action.createFlow.button"),
    },
    restore_flow_version: {
      icon: RotateCcw,
      title: t("assistant.action.restore.title", {
        version: asNumber(payload.version_number),
      }),
      detail: asText(payload.description),
      note: "",
      button: t("assistant.action.restore.button"),
    },
    create_api_key: {
      icon: KeyRound,
      title: t("assistant.action.apiKey.title"),
      detail: t("assistant.action.apiKey.detail", {
        name: asText(payload.name),
        count: asNumber(payload.expires_in_days),
      }),
      note: t("assistant.action.apiKey.fullAccess"),
      button: t("assistant.action.apiKey.button"),
    },
  }[kind];

  // Focus follows the person's action to its result, so it never drops to the page.
  useEffect(() => {
    if (
      acted.current &&
      (status !== "pending" || createdKey || createdFlowId)
    ) {
      resultRef.current?.focus();
    }
  }, [status, createdKey, createdFlowId]);

  const run = async () => {
    acted.current = true;
    setIsRunning(true);
    try {
      if (kind === "create_flow") {
        const flow = await addFlow({
          name: asText(payload.name),
          description: asText(payload.description),
          data: payload.data as IPostAddFlow["data"],
          is_component: false,
          folder_id: folderId,
          endpoint_name: undefined,
          icon: undefined,
          gradient: undefined,
          tags: undefined,
          mcp_enabled: undefined,
        });
        setCreatedFlowId(flow.id);
      } else if (kind === "restore_flow_version") {
        // useAssistantRevert reports its own errors; only a confirmed restore resolves the card.
        await revert(asText(payload.version_id), {
          onSuccess: () => onResolve("done"),
        });
        return;
      } else {
        const expiresAt = new Date(
          Date.now() + asNumber(payload.expires_in_days) * DAY_MS,
        ).toISOString();
        const created = await createApiKey(asText(payload.name), expiresAt);
        setCreatedKey(asText(created?.api_key));
      }
      onResolve("done");
    } catch {
      setErrorData({ title: t("assistant.action.failed") });
    } finally {
      setIsRunning(false);
    }
  };

  if (!isAgenticActionKind(kind) || !content) return null;

  const resultText =
    status === "dismissed"
      ? t("assistant.action.dismissed")
      : createdKey
        ? t("assistant.action.apiKey.shownOnce")
        : status === "done" || createdFlowId
          ? t("assistant.action.done")
          : "";
  const Icon = content.icon;
  return (
    <section
      aria-labelledby={titleId}
      data-testid={`assistant-action-${kind}`}
      className="mt-2 flex flex-col gap-2 rounded-md border border-border bg-muted/40 p-3 text-sm"
    >
      <div className="flex items-center gap-2 font-medium">
        <Icon className="h-4 w-4 shrink-0" aria-hidden="true" />
        <h3 id={titleId} className="text-sm font-medium">
          {content.title}
        </h3>
      </div>
      {content.detail && (
        <p className="text-muted-foreground">{content.detail}</p>
      )}
      {content.note && status === "pending" && (
        <p className="text-muted-foreground">{content.note}</p>
      )}
      {status === "pending" && isOtherFlow && (
        <p className="text-muted-foreground">
          {t("assistant.action.restore.otherFlow")}
        </p>
      )}
      {status === "pending" && (
        <div className="flex gap-2">
          <Button
            size="sm"
            onClick={run}
            loading={isRunning}
            disabled={isOtherFlow}
          >
            {content.button}
          </Button>
          <Button
            size="sm"
            variant="ghost"
            onClick={() => {
              acted.current = true;
              onResolve("dismissed");
            }}
            disabled={isRunning}
          >
            {t("assistant.action.dismiss")}
          </Button>
        </div>
      )}
      <p
        ref={resultRef}
        role="status"
        tabIndex={-1}
        className={
          resultText
            ? "flex w-fit items-center gap-1.5 rounded-sm text-muted-foreground focus-visible:outline-none focus-visible:ring-1 focus-visible:ring-ring"
            : "sr-only"
        }
      >
        {resultText && status !== "dismissed" && !createdKey && (
          <Check className="h-3.5 w-3.5" aria-hidden="true" />
        )}
        {resultText}
      </p>
      {createdFlowId && (
        <Button
          size="sm"
          variant="outline"
          className="w-fit"
          onClick={() =>
            navigate(
              `/flow/${createdFlowId}${folderId ? `/folder/${folderId}` : ""}`,
            )
          }
        >
          {t("assistant.action.createFlow.open")}
        </Button>
      )}
      {createdKey && (
        <div className="flex flex-col gap-1.5">
          <div className="flex items-center gap-2">
            <input
              readOnly
              value={createdKey}
              aria-label={t("assistant.action.apiKey.label")}
              data-testid="assistant-action-api-key-value"
              className="min-w-0 flex-1 rounded-md border border-border bg-background px-2 py-1 font-mono text-xs"
              onFocus={(event) => event.currentTarget.select()}
            />
            <Button
              size="sm"
              variant="outline"
              onClick={() => createdKey && copy(createdKey)}
              aria-label={t("assistant.action.apiKey.copy")}
            >
              {isCopied ? (
                <Check className="h-3.5 w-3.5" aria-hidden="true" />
              ) : (
                <Copy className="h-3.5 w-3.5" aria-hidden="true" />
              )}
            </Button>
          </div>
        </div>
      )}
    </section>
  );
}
