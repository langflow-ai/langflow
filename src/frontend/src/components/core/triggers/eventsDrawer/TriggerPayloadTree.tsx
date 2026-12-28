import { useTranslation } from "react-i18next";
import StructuredValueTree from "@/components/core/structuredValueTree";

/** Only renders the normalized, already redacted payload returned by the API. */
export default function TriggerPayloadTree({ payload }: { payload: unknown }) {
  const { t } = useTranslation();
  return (
    <StructuredValueTree
      value={payload}
      rootLabel={t("triggers.events.payload")}
      testId="trigger-event-payload"
    />
  );
}
