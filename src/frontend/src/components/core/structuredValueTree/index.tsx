import { useMemo } from "react";
import { cn } from "@/utils/utils";
import {
  type SelectValuePath,
  StructuredValueField,
  type StructuredValueTreeSettings,
} from "./StructuredValueField";
import {
  indexValueAnnotations,
  type ValueAnnotation,
} from "./value-annotations";
import type { ValuePath } from "./value-path";

export type { SelectValuePath } from "./StructuredValueField";
export type {
  ValueAnnotation,
  ValueAnnotationKind,
} from "./value-annotations";
export {
  formatValuePath,
  isSameValuePath,
  isValuePathAncestor,
  type ValuePath,
  type ValuePathSegment,
  valuePathKey,
} from "./value-path";

const ROOT_PATH: ValuePath = [];

export interface StructuredValueTreeProps {
  /** Any JSON-like value. It is rendered as text and never as markup. */
  value: unknown;
  /** Label of the root row, such as "Payload" or an output name. */
  rootLabel: string;
  /**
   * Notes about values that were masked, shortened, or could not be
   * serialized, keyed by path. Without them every value renders as given.
   */
  annotations?: readonly ValueAnnotation[];
  testId?: string;
  className?: string;
  /**
   * Collections shallower than this start expanded. The root is at depth 0,
   * so the default of 1 opens only the root.
   */
  defaultExpandDepth?: number;
  /**
   * Makes every row selectable with a button. The callback receives the
   * row's path, its value, and the annotations at that path.
   */
  onSelectPath?: SelectValuePath;
  /**
   * Starts the ancestors of this row expanded when the tree mounts. With
   * `onSelectPath`, the row is also marked as selected.
   */
  selectedPath?: ValuePath | null;
}

/**
 * Read-only, expandable view of a structured value. Collections render lazily
 * and page their children, so very large or deeply nested values stay cheap.
 */
export default function StructuredValueTree({
  value,
  rootLabel,
  annotations,
  testId = "structured-value-tree",
  className,
  defaultExpandDepth = 1,
  onSelectPath,
  selectedPath,
}: StructuredValueTreeProps) {
  const annotationIndex = useMemo(
    () => indexValueAnnotations(annotations),
    [annotations],
  );
  const settings = useMemo<StructuredValueTreeSettings>(
    () => ({
      annotations: annotationIndex,
      defaultExpandDepth,
      rootLabel,
      selectedPath,
      onSelectPath,
    }),
    [
      annotationIndex,
      defaultExpandDepth,
      rootLabel,
      selectedPath,
      onSelectPath,
    ],
  );
  return (
    <div
      className={cn(
        "min-w-0 break-all rounded-md border bg-muted p-3 font-mono text-xs",
        className,
      )}
      data-testid={testId}
    >
      <ul>
        <StructuredValueField
          label={rootLabel}
          value={value}
          path={ROOT_PATH}
          depth={0}
          settings={settings}
        />
      </ul>
    </div>
  );
}
