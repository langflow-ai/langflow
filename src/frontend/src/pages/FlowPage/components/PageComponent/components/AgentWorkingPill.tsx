import { useTranslation } from "react-i18next";
import ForwardedIconComponent from "@/components/common/genericIconComponent";

interface AgentWorkingPillProps {
  summary?: string;
}

/**
 * Tells the person why the canvas does not respond while an outside agent edits
 * the flow. Screen readers hear the same from the canvas status region.
 */
export function AgentWorkingPill({ summary }: AgentWorkingPillProps) {
  const { t } = useTranslation();
  return (
    <div
      data-testid="agent-working-pill"
      aria-hidden="true"
      className="agent-working-pill pointer-events-none absolute left-1/2 top-16 z-10 flex max-w-[min(36rem,calc(100%-2rem))] -translate-x-1/2 items-center gap-2 rounded-full px-3 py-1.5 text-xs font-semibold text-black shadow-md dark:text-white"
    >
      <ForwardedIconComponent name="Lock" className="h-3.5 w-3.5 shrink-0" />
      <span className="shrink-0">{t("agentActivity.working")}</span>
      {summary && <span className="truncate font-normal">· {summary}</span>}
    </div>
  );
}
