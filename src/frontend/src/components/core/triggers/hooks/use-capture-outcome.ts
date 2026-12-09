import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import type { TriggerRead } from "@/controllers/API/queries/triggers";
import useAlertStore from "@/stores/alertStore";
import { useTriggerInspectorStore } from "@/stores/triggerInspectorStore";
import { sourceKeyOf } from "../helpers/trigger-presentation";

/**
 * Follows the trigger's newest capture from poll to poll. When it captures an
 * event, the tab that started listening opens that event in the drawer. Any
 * other tab that saw it listening shows a notice instead, so a second window
 * on the same flow is never taken over. Call it once per trigger node.
 */
export function useCaptureOutcome(trigger: TriggerRead): void {
  const { t } = useTranslation();
  const setSuccessData = useAlertStore((state) => state.setSuccessData);
  const openInspector = useTriggerInspectorStore((state) => state.open);
  const takeCaptureStarted = useTriggerInspectorStore(
    (state) => state.takeCaptureStarted,
  );
  // The capture this mount last saw listening, so a notice follows only a
  // change it watched happen.
  const watched = useRef<string | null>(null);
  const captureId = trigger.capture?.id;
  const state = trigger.capture?.state;
  const eventId = trigger.capture?.event_id;
  const triggerId = trigger.id;
  const name = trigger.name;
  const providerKey = sourceKeyOf(trigger);

  useEffect(() => {
    if (!captureId || !state) return;
    if (state === "listening") {
      watched.current = captureId;
      return;
    }
    const startedHere = takeCaptureStarted(captureId);
    const sawItListen = watched.current === captureId;
    watched.current = null;
    if (state !== "captured" || !eventId) return;
    if (startedHere) {
      openInspector(triggerId, eventId);
    } else if (sawItListen) {
      setSuccessData({
        title: t("triggers.alerts.captured", {
          name,
          provider: t(providerKey),
        }),
      });
    }
  }, [
    captureId,
    state,
    eventId,
    triggerId,
    name,
    providerKey,
    openInspector,
    takeCaptureStarted,
    setSuccessData,
    t,
  ]);
}
