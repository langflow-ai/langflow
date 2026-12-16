import { useCallback } from "react";
import { formatRunFailure } from "@/controllers/API/helpers/format-run-refusal";
import useAlertStore from "@/stores/alertStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import { usePlaygroundStore } from "@/stores/playgroundStore";
import { useUtilityStore } from "@/stores/utilityStore";

/**
 * Sends the chat draft from the Playground modal and the shareable playground.
 * A failed run keeps its reason in the chat (the alert toast closes on its own),
 * and a run the server never accepted gives the draft back.
 */
export const useIOSendMessage = ({
  sessionId,
  chatInputId,
}: {
  sessionId: string;
  chatInputId?: string;
}) => {
  const buildFlow = useFlowStore((state) => state.buildFlow);
  const isBuilding = useFlowStore((state) => state.isBuilding);
  const flowId = useFlowsManagerStore((state) => state.currentFlowId);
  const chatValue = useUtilityStore((state) => state.chatValueStore);
  const setChatValue = useUtilityStore((state) => state.setChatValueStore);
  const eventDeliveryConfig = useUtilityStore((state) => state.eventDelivery);

  return useCallback(
    async ({
      repeat = 1,
      files,
    }: {
      repeat: number;
      files?: string[];
    }): Promise<void> => {
      if (isBuilding) return;
      const { setRunError } = usePlaygroundStore.getState();
      setRunError(null);
      setChatValue("");
      for (let i = 0; i < repeat; i++) {
        const previousError = useAlertStore.getState().errorData;
        // Set again by every run that starts, so an unchanged value is not this send's.
        const previousBuildInfo = useFlowStore.getState().buildInfo;
        // The reason as the alert put it, when this run raised one. With
        // `runError`, only an alert that names it counts: another part of the
        // app may have raised one while the run was pending.
        const alertedReason = (runError?: string) => {
          const shown = useAlertStore.getState().errorData;
          if (shown === previousError) return "";
          if (
            runError &&
            shown.title !== runError &&
            !shown.list?.includes(runError)
          ) {
            return "";
          }
          return shown.list?.join("\n") || shown.title;
        };
        let accepted = false;
        await buildFlow({
          input_value: chatValue,
          startNodeId: chatInputId,
          files: files,
          silent: true,
          session: sessionId,
          eventDelivery: eventDeliveryConfig,
          onUserMessage: () => {
            accepted = true;
          },
        }).catch((err) => {
          console.error(err);
          setRunError({
            flowId,
            message: alertedReason() || formatRunFailure(err),
          });
          throw err;
        });
        const { buildInfo } = useFlowStore.getState();
        if (
          buildInfo !== previousBuildInfo &&
          buildInfo?.success === false &&
          buildInfo.error?.length
        ) {
          const message =
            alertedReason(buildInfo.error[0]) || buildInfo.error.join("\n");
          setRunError({ flowId, message });
          if (accepted) return;
          // Nothing reached the chat: reject so ChatInput gives back the text
          // and the attachments it already cleared.
          setChatValue(chatValue);
          throw new Error(message);
        }
      }
    },
    [
      isBuilding,
      flowId,
      chatValue,
      chatInputId,
      sessionId,
      buildFlow,
      eventDeliveryConfig,
      setChatValue,
    ],
  );
};
