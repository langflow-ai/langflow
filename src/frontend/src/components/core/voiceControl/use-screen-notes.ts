import { type RefObject, useEffect } from "react";
import { useLocation } from "react-router-dom";
import useFlowStore from "@/stores/flowStore";
import type { VoiceSession } from "./voice-session";

const SETTLE_MS = 500;

/** Keeps the voice model aware of the page, the open flow and what is selected, so "this one" works. */
export function useScreenNotes(
  live: boolean,
  session: RefObject<VoiceSession | null>,
): void {
  const { pathname } = useLocation();
  const flowName = useFlowStore((state) =>
    state.onFlowPage ? state.currentFlow?.name : undefined,
  );
  const selected = useFlowStore((state) =>
    state.nodes
      .filter((node) => node.selected)
      .slice(0, 5)
      .map((node) => node.id)
      .join(", "),
  );

  useEffect(() => {
    if (!live) return;
    const timer = setTimeout(() => {
      const parts = [`The person now sees ${pathname}.`];
      if (flowName) parts.push(`Open flow: ${JSON.stringify(flowName)}.`);
      if (selected) parts.push(`Selected components: ${selected}.`);
      session.current?.note(parts.join(" "));
    }, SETTLE_MS);
    return () => clearTimeout(timer);
  }, [live, pathname, flowName, selected, session]);
}
