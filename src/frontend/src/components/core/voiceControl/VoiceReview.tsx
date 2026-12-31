import { useEffect, useRef } from "react";
import { useTranslation } from "react-i18next";
import { Button } from "@/components/ui/button";
import {
  type VoiceReview as Review,
  useVoiceControlStore,
} from "@/stores/voiceControlStore";
import { focusOrb } from "./orb-focus";

type Props = { onAnswer: (approve: boolean) => void };

/** What needs a yes before it happens. The person can also answer by voice. */
export function VoiceReview({ onAnswer }: Props) {
  const review = useVoiceControlStore((state) => state.review);
  // Keyed, so a click that began on one review never lands on the next.
  return review ? (
    <ReviewCard key={review.id} review={review} onAnswer={onAnswer} />
  ) : null;
}

function ReviewCard({ review, onAnswer }: Props & { review: Review }) {
  const { t } = useTranslation();
  const cancel = useRef<HTMLButtonElement>(null);
  const before = useRef(document.activeElement);

  useEffect(() => {
    const { current: previous } = before;
    cancel.current?.focus();
    return () => {
      if (document.activeElement !== document.body) return;
      if (previous instanceof HTMLElement && previous !== document.body) {
        previous.focus();
      }
      if (document.activeElement === document.body) focusOrb();
    };
  }, []);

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
          ref={cancel}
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
