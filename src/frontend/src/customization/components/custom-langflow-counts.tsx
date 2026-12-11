import { LangflowCounts } from "@/components/core/appHeaderComponent/components/langflow-counts";

// The header renders this slot unwrapped, so the slot decides what hides on a
// narrow window. A distribution can keep its own items visible there.
export function CustomLangflowCounts() {
  return (
    <div className="hidden whitespace-nowrap pr-2 lg:inline-flex lg:items-center">
      <LangflowCounts />
    </div>
  );
}

export default CustomLangflowCounts;
