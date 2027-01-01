import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { useVoiceControlStore } from "@/stores/voiceControlStore";

/** Shows where the assistant is about to click or type. */
export function AssistantCursor() {
  const cursor = useVoiceControlStore((state) => state.cursor);
  if (!cursor) return null;
  return (
    <div
      aria-hidden="true"
      data-voice-control
      data-testid="voice-control-cursor"
      className="pointer-events-none fixed left-0 top-0 z-[60] text-primary transition-transform duration-200 ease-out motion-reduce:transition-none"
      style={{ transform: `translate(${cursor.x}px, ${cursor.y}px)` }}
    >
      <ForwardedIconComponent
        name="MousePointer2"
        className="h-6 w-6 fill-current drop-shadow"
      />
    </div>
  );
}
