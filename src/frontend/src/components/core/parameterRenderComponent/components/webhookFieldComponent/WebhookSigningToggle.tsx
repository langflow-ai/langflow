import { useTranslation } from "react-i18next";
import { ENABLE_TRIGGERS } from "@/customization/feature-flags";
import useFlowStore from "@/stores/flowStore";
import { useTypesStore } from "@/stores/typesStore";
import { isTriggerComponent } from "@/utils/trigger-component";
import type { InputProps } from "../../types";
import ToggleShadComponent from "../toggleShadComponent";

export default function WebhookSigningToggle(props: InputProps<boolean>) {
  const { t } = useTranslation();
  // The server filters the trigger catalog by policy. Keep API-key mode usable.
  const allowed = useTypesStore((state) =>
    Boolean(state.data.triggers?.InboundWebhookTrigger),
  );
  const otherTrigger = useFlowStore((state) =>
    state.nodes.some(
      (node) =>
        node.id !== props.nodeId &&
        node.type !== "noteNode" &&
        isTriggerComponent(node.data.node, node.data.type),
    ),
  );
  if (props.showParameter === false) return null;
  if (!props.value && (!ENABLE_TRIGGERS || !allowed)) {
    return (
      <span className="text-xs text-muted-foreground">
        {t("triggers.node.signingUnavailable")}
      </span>
    );
  }
  if (!props.value && otherTrigger) {
    return (
      <span className="text-xs text-muted-foreground">
        {t("triggers.palette.oneTrigger")}
      </span>
    );
  }
  return <ToggleShadComponent {...props} size="medium" />;
}
