import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import { useVoiceControlStore } from "@/stores/voiceControlStore";

/** What needs a yes before it happens. The person can also answer by voice. */
export function VoiceReview({
  onAnswer,
}: {
  onAnswer: (approve: boolean) => void;
}) {
  const { t } = useTranslation();
  const review = useVoiceControlStore((state) => state.review);
  if (!review) return null;

  return (
    <div
      role="alertdialog"
      aria-labelledby="voice-review-title"
      aria-describedby="voice-review-action"
      className="voice-review pointer-events-auto flex w-80 max-w-[calc(100vw-2rem)] flex-col gap-2 rounded-xl border bg-background p-3 text-sm"
      data-testid="voice-control-review"
    >
      <p id="voice-review-title" className="font-medium">
        {t("voiceControl.review.title")}
      </p>
      <p id="voice-review-action" className="break-words">
        {review.action}
      </p>
      <div className="flex justify-end gap-2">
        <Button
          variant="outline"
          size="sm"
          onClick={() => onAnswer(false)}
          data-testid="voice-control-decline"
        >
          {t("voiceControl.review.decline")}
        </Button>
        <Button
          variant="destructive"
          size="sm"
          onClick={() => onAnswer(true)}
          data-testid="voice-control-approve"
        >
          {t("voiceControl.review.approve")}
        </Button>
      </div>
    </div>
  );
}
