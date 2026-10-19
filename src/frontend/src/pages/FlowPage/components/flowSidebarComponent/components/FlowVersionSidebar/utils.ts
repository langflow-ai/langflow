import type { RevisionVersion } from "@/types/flow/revision";
import type { FlowVersionEntry } from "@/types/flow/version";
import { uiLocale } from "@/utils/format-date";

/** A saved version pinned on the timeline, in the shape the version list uses. */
export function versionEntryOf(
  version: RevisionVersion,
  flowId: string,
): FlowVersionEntry {
  return {
    id: version.id,
    flow_id: flowId,
    user_id: version.saved_by?.id ?? "",
    version_number: version.version_number,
    version_tag: version.version_tag,
    description: version.description,
    created_at: version.created_at,
    username: version.saved_by?.username ?? null,
    operation_revision: version.operation_revision,
  };
}

export function formatTimestamp(dateStr: string): string {
  const date = new Date(dateStr);
  if (isNaN(date.getTime())) return "Unknown date";
  return date.toLocaleDateString(uiLocale(), {
    month: "short",
    day: "numeric",
    hour: "2-digit",
    minute: "2-digit",
  });
}

// Reason slugs the OSS backend writes to `retained_reason`. Other values
// (for example from an extension) are shown as written.
// A Map, so a reason such as "toString" never matches an Object prototype key.
const PROTECTED_REASON_KEYS = new Map<string, string>([
  ["evaluation", "version.protectedReason.evaluation"],
  ["admin-upgrade-repair", "version.protectedReason.upgradeRepair"],
]);

/** Tells the user why a retained version is protected from deletion. */
export function protectedReasonText(
  reason: string | null | undefined,
  t: (key: string, options?: Record<string, string>) => string,
): string {
  const trimmed = reason?.trim().replace(/\.+$/, "");
  if (!trimmed) return t("version.protectedReason.unknown");
  const key = PROTECTED_REASON_KEYS.get(trimmed);
  return key ? t(key) : t("version.protectedReason.other", { reason: trimmed });
}
