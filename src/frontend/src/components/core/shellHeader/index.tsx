import {
  createContext,
  type ReactNode,
  useContext,
  useMemo,
  useState,
} from "react";
import { createPortal } from "react-dom";
import ForwardedIconComponent from "@/components/common/genericIconComponent";
import { cn } from "@/utils/utils";

interface ShellHeaderSlots {
  left: HTMLElement | null;
  right: HTMLElement | null;
}

const ShellHeaderContext = createContext<ShellHeaderSlots | null>(null);

/**
 * One content column for every shell page (Agents, Scheduled, Settings…), so
 * text and cards start at the same left edge whichever page is open.
 */
export const PAGE_CONTAINER =
  "mx-auto flex w-full max-w-6xl flex-col gap-6 px-8 pb-8 pt-2";

/** Owned by the app shell: exposes its top bar's left/right slots to pages. */
export function useShellHeaderSlots() {
  const [left, setLeft] = useState<HTMLElement | null>(null);
  const [right, setRight] = useState<HTMLElement | null>(null);
  const slots = useMemo(() => ({ left, right }), [left, right]);
  return { slots, setLeft, setRight };
}

export const ShellHeaderProvider = ShellHeaderContext.Provider;

/**
 * Lets a page put its tabs (left) and search / create actions (right) in the
 * shell's top bar, the way chat apps do. Outside the shell (standalone renders,
 * unit tests) the content simply renders in place.
 */
export function ShellHeader({
  left,
  right,
  fallbackClassName,
}: {
  left?: ReactNode;
  right?: ReactNode;
  fallbackClassName?: string;
}) {
  const slots = useContext(ShellHeaderContext);
  if (!slots) {
    if (!left && !right) return null;
    return (
      <div
        className={cn(
          "flex items-center justify-between gap-3",
          fallbackClassName,
        )}
      >
        <div className="flex items-center gap-2">{left}</div>
        <div className="flex items-center gap-2">{right}</div>
      </div>
    );
  }
  return (
    <>
      {left && slots.left ? createPortal(left, slots.left) : null}
      {right && slots.right ? createPortal(right, slots.right) : null}
    </>
  );
}

/** Chip look for any tab trigger (also Radix ``TabsTrigger`` via data-state). */
export const CHIP_TAB_CLASS =
  "flex h-8 items-center gap-1.5 whitespace-nowrap rounded-full border-0 px-3.5 py-0 text-sm font-normal text-muted-foreground transition-colors hover:bg-muted/60 hover:text-foreground focus-visible:-outline-offset-2 aria-selected:bg-muted aria-selected:font-medium aria-selected:text-foreground data-[state=active]:border-b-0 data-[state=active]:bg-muted data-[state=active]:font-medium data-[state=active]:text-foreground";

/** Pill tabs, as in chat apps' top bars. */
export function ChipTabs<T extends string>({
  tabs,
  value,
  onChange,
}: {
  tabs: { value: T; label: ReactNode; testId?: string; id?: string }[];
  value: T;
  onChange: (value: T) => void;
}) {
  return (
    <div className="flex items-center gap-1" role="tablist">
      {tabs.map((tab) => (
        <button
          key={tab.value}
          type="button"
          role="tab"
          id={tab.id}
          aria-selected={tab.value === value}
          onClick={() => onChange(tab.value)}
          data-testid={tab.testId}
          className={CHIP_TAB_CLASS}
        >
          {tab.label}
        </button>
      ))}
    </div>
  );
}

/** Rounded search field sized for the top bar. */
export function HeaderSearch({
  value,
  onChange,
  placeholder,
  testId,
}: {
  value: string;
  onChange: (value: string) => void;
  placeholder: string;
  testId?: string;
}) {
  return (
    <label className="flex h-8 w-56 items-center gap-2 rounded-full border border-border/60 bg-background px-3 text-sm text-muted-foreground transition-colors focus-within:border-ring focus-within:text-foreground lg:w-72">
      <ForwardedIconComponent name="Search" className="h-4 w-4 shrink-0" />
      <input
        value={value}
        onChange={(event) => onChange(event.target.value)}
        placeholder={placeholder}
        aria-label={placeholder}
        data-testid={testId}
        className="min-w-0 flex-1 bg-transparent text-foreground outline-none placeholder:text-muted-foreground"
      />
    </label>
  );
}

/** The light pill "create" button of chat apps' top bars. */
export function HeaderCreateButton({
  label,
  onClick,
  testId,
  id,
}: {
  label: string;
  onClick: () => void;
  testId?: string;
  id?: string;
}) {
  return (
    <button
      type="button"
      onClick={onClick}
      id={id}
      data-testid={testId}
      className="flex h-8 items-center gap-1.5 whitespace-nowrap rounded-full bg-primary px-3.5 text-sm font-medium text-primary-foreground transition-opacity hover:opacity-90"
    >
      <ForwardedIconComponent name="Plus" className="h-4 w-4" />
      {label}
    </button>
  );
}
