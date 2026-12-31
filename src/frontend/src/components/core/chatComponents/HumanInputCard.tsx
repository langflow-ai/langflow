import { useState } from "react";
import { useTranslation } from "react-i18next";
import Markdown from "react-markdown";
import remarkGfm from "remark-gfm";
import { Button } from "@/components/ui/button";
import { Input } from "@/components/ui/input";
import { queryClient } from "@/contexts";
import {
  getResumeContext,
  markHumanInputSubmitted,
} from "@/controllers/API/agui/human-input-card";
import { consumeBackgroundEvents } from "@/controllers/API/agui/run-flow-bridge";
import { useResumeWorkflow } from "@/controllers/API/queries/workflows/use-resume-workflow";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import { useHitlStore } from "@/stores/hitlStore";
import type { InteractiveContent } from "@/types/chat";
import ForwardedIconComponent from "../../common/genericIconComponent";

export interface HumanInputDecision {
  action_id: string;
  values: Record<string, string>;
}

// Standard Langflow button variants: Approve is the primary action, Reject the
// destructive one; everything else stays a neutral outline.
function decisionVariant(
  actionId: string,
): "default" | "destructive" | "outline" {
  if (actionId === "approve") return "default";
  if (actionId === "reject") return "destructive";
  return "outline";
}

/**
 * Interactive human-in-the-loop card: a prompt, optional editable form fields, and
 * one button per decision. Mirrors the convergent HITL pattern (a paused turn the
 * user resolves inline) using Langflow's own components. Submit is single-use in the
 * UI (best-effort; the server is authoritative and returns 409 on a stale resume).
 */
export default function HumanInputCard({
  content,
  onSubmit,
  submitted = false,
}: {
  content: InteractiveContent;
  onSubmit?: (decision: HumanInputDecision) => void;
  submitted?: boolean;
}) {
  const { t } = useTranslation();
  const [values, setValues] = useState<Record<string, string>>({});
  const [localChosen, setLocalChosen] = useState<string | null>(null);
  const fields = content.schema ?? content.fields ?? [];
  const { mutate: resume, isPending } = useResumeWorkflow();
  const setErrorData = useAlertStore((s) => s.setErrorData);
  // Derive from the persisted/cached content first so the choice survives re-renders
  // (the resume reattach replays the stream and re-renders the message list).
  const chosen = content.submitted_action ?? localChosen;
  const isSuperseded = content.superseded === true && chosen === null;
  const isSubmitted = submitted || chosen !== null || isSuperseded;

  // Resume the suspended run and reattach to its durable event stream so the
  // continued run renders into the same chat session.
  const resumeRun = (decision: HumanInputDecision) => {
    const jobId = content.job_id;
    if (!jobId) {
      setErrorData({ title: t("humanInput.cannotResumeMissingJobId") });
      return;
    }
    resume(
      { jobId, requestId: content.request_id, decision },
      {
        onSuccess: () => {
          setLocalChosen(decision.action_id);
          markHumanInputSubmitted(content.request_id, decision.action_id);
          const flowStore = useFlowStore.getState();
          flowStore.setAwaitingInput(false);
          // Resolve the canvas badge now — covers the reconnect path with no reattach.
          useHitlStore.getState().clear();
          // Resume synchronously drops this pause from the pending list and stamps submitted_action
          // on the card; refetch both so every surface re-derives as resolved (reattach won't).
          void queryClient.invalidateQueries({
            queryKey: ["useGetPendingWorkflows"],
          });
          void queryClient.invalidateQueries({
            queryKey: ["useGetMessagesQuery"],
          });
          const reattach = getResumeContext(content.request_id);
          if (reattach) {
            flowStore.setIsBuilding(true);
            void consumeBackgroundEvents(
              reattach.jobId,
              { ...reattach.opts, silent: true },
              undefined,
              {
                skipCardInjection: true,
              },
            );
          }
        },
        onError: (err: Error) => {
          const status = (err as { response?: { status?: number } })?.response
            ?.status;
          if (status === 409) {
            void queryClient.invalidateQueries({
              queryKey: ["useGetPendingWorkflows"],
            });
            void queryClient.invalidateQueries({
              queryKey: ["useGetMessagesQuery"],
            });
            return;
          }
          setErrorData({
            title: t("humanInput.resumeFailed"),
            list: [err.message],
          });
        },
      },
    );
  };

  const handleDecision = (actionId: string) => {
    if (isSubmitted || isPending) return;
    const decision = { action_id: actionId, values };
    if (onSubmit) {
      onSubmit(decision);
      setLocalChosen(actionId);
    } else {
      resumeRun(decision);
    }
  };

  return (
    <div
      data-testid="human-input-card"
      className="flex flex-col overflow-hidden rounded-xl border border-border bg-background"
    >
      <div className="flex items-center gap-2 border-b border-border bg-muted px-4 py-3 text-base font-semibold text-primary">
        <ForwardedIconComponent
          name={isSuperseded ? "CircleOff" : isSubmitted ? "Check" : "Pause"}
          className={
            isSuperseded
              ? "h-5 w-5 text-muted-foreground"
              : isSubmitted
                ? "h-5 w-5 text-accent-emerald-foreground"
                : "h-5 w-5 text-accent-indigo-foreground"
          }
        />
        <span>
          {isSuperseded
            ? t("humanInput.superseded")
            : isSubmitted
              ? t("humanInput.submitted")
              : t("humanInput.waitingForInput")}
        </span>
      </div>

      <div className="flex flex-col gap-3 px-4 py-3">
        <div className="prose prose-sm dark:prose-invert max-w-none text-sm text-muted-foreground">
          {content.prompt ? (
            <Markdown remarkPlugins={[remarkGfm]}>{content.prompt}</Markdown>
          ) : (
            <p>{t("humanInput.waitingFallback")}</p>
          )}
        </div>

        {fields.length > 0 && (
          <div className="flex flex-col gap-2">
            {fields.map((field) => (
              <label key={field.name} className="flex flex-col gap-1 text-xs">
                <span className="text-muted-foreground">
                  {field.name}
                  {field.required ? " *" : ""}
                </span>
                <Input
                  data-testid={`human-input-field-${field.name}`}
                  disabled={isSubmitted || isPending}
                  value={values[field.name] ?? ""}
                  onChange={(e) =>
                    setValues((prev) => ({
                      ...prev,
                      [field.name]: e.target.value,
                    }))
                  }
                />
              </label>
            ))}
          </div>
        )}

        <div className="flex flex-wrap gap-2">
          {content.options
            .filter((option) => chosen === null || option.action_id === chosen)
            .map((option) => (
              <Button
                key={option.action_id}
                data-testid={`human-input-decision-${option.action_id}`}
                variant={decisionVariant(option.action_id)}
                size="md"
                disabled={isSubmitted || isPending}
                onClick={() => handleDecision(option.action_id)}
              >
                {chosen === option.action_id && (
                  <ForwardedIconComponent
                    name="Check"
                    className="mr-1 h-3.5 w-3.5"
                  />
                )}
                {option.label || option.action_id}
              </Button>
            ))}
        </div>
      </div>
    </div>
  );
}
