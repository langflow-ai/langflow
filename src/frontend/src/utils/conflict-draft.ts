import { cloneDeep, isEqual } from "lodash";
import type { FlowType } from "@/types/flow";
import { isSecretEntry } from "@/utils/flow-diff";
import {
  cleanMcpConfig,
  type MCPServerValue,
} from "@/utils/helpers/clean-mcp-config";

/**
 * Keeps unsaved work alive when a save has been refused.
 *
 * Between the refusal and the duplicate, the only copy of someone's work is the
 * tab. That gap can last minutes while they read a diff and decide, and a reload
 * in the middle of it used to lose everything.
 *
 * The draft is offered back, never applied automatically: silently resurrecting
 * work drops people into a conflict they did not ask to re-enter.
 */

export type ConflictDraft = {
  flowId: string;
  userId: string;
  /** The version the draft was built on; the next save will conflict again, correctly. */
  versionToken: string | null;
  savedAt: string;
  data: FlowType["data"];
  /**
   * The graph at ``versionToken``. A reload replaces the baseline with the
   * server's newer version, and diffing the restored work against that credits
   * the other person's changes to the draft.
   */
  baseData?: FlowType["data"];
  /** True when the scrubber cleared secret fields, so the restore can say so. */
  secretsCleared: boolean;
};

// Comfortably above the largest flow measured (342 KB) and well under the point
// where a single key threatens the origin's quota.
const MAX_DRAFT_BYTES = 2_000_000;

const key = (userId: string, flowId: string) => `lf_draft_${userId}_${flowId}`;

/** Scrub a draft-owned graph in place and report whether a secret was removed. */
const scrubDraftData = (data: FlowType["data"] | undefined): boolean => {
  let secretsCleared = false;
  for (const node of data?.nodes ?? []) {
    if (node?.type !== "genericNode" || !node.data?.node) continue;
    const component = node.data.node;
    for (const [name, field] of Object.entries(component.template ?? {})) {
      // The variable picker sets this flag. A literal credential can also look like a variable name.
      if (isSecretEntry(field) && field.load_from_db !== true) {
        if (field.value != null && field.value !== "") secretsCleared = true;
        field.value = "";
        field.load_from_db = false;
      }
      if (
        name === "mcp_server" &&
        field?.value &&
        typeof field.value === "object"
      ) {
        const cleaned = cleanMcpConfig(
          cloneDeep(field.value as MCPServerValue),
          { forDraft: true },
        );
        if (!isEqual(cleaned, field.value)) {
          field.value = cleaned;
          secretsCleared = true;
        }
      }
    }
    if (scrubDraftData(component.flow?.data)) secretsCleared = true;
  }
  return secretsCleared;
};

/**
 * Store the draft. Never throws: a browser that refuses to store must not also
 * break the conflict dialog, which is the exit that has to keep working.
 */
export const saveConflictDraft = (
  userId: string | null | undefined,
  flow: FlowType,
  versionToken: string | null,
  baseData?: FlowType["data"],
): boolean => {
  if (!userId || !flow?.id || !Array.isArray(flow.data?.nodes)) return false;
  try {
    const data = cloneDeep(flow.data);
    const secretsCleared = scrubDraftData(data);
    // Scrub both graphs so redaction does not appear as a change to the draft.
    const scrubbedBase = cloneDeep(baseData);
    scrubDraftData(scrubbedBase);
    const draft: ConflictDraft = {
      flowId: flow.id,
      userId,
      versionToken,
      savedAt: new Date().toISOString(),
      data,
      ...(scrubbedBase && { baseData: scrubbedBase }),
      secretsCleared,
    };
    const payload = JSON.stringify(draft);
    if (payload.length > MAX_DRAFT_BYTES) return false;
    localStorage.setItem(key(userId, flow.id), payload);
    return true;
  } catch {
    return false;
  }
};

/** The draft for this person and this flow, or null. Another user's is never returned. */
export const readConflictDraft = (
  userId: string | null | undefined,
  flowId: string | null | undefined,
): ConflictDraft | null => {
  if (!userId || !flowId) return null;
  try {
    const storageKey = key(userId, flowId);
    const raw = localStorage.getItem(storageKey);
    if (!raw) return null;
    const draft = JSON.parse(raw) as ConflictDraft;
    if (draft.userId !== userId || draft.flowId !== flowId) return null;
    if (!Array.isArray(draft.data?.nodes)) return null;
    // Repair drafts stored before literal credentials were always cleared.
    const secretsCleared = scrubDraftData(draft.data);
    const baselineScrubbed = scrubDraftData(draft.baseData);
    if (secretsCleared || baselineScrubbed) {
      if (secretsCleared) draft.secretsCleared = true;
      try {
        localStorage.setItem(storageKey, JSON.stringify(draft));
      } catch {
        // The scrubbed draft is still safe to restore if storage refuses the write.
      }
    }
    return draft;
  } catch {
    return null;
  }
};

export const clearConflictDraft = (
  userId: string | null | undefined,
  flowId: string | null | undefined,
): void => {
  if (!userId || !flowId) return;
  try {
    localStorage.removeItem(key(userId, flowId));
  } catch {
    // A browser that will not let us clear it will not have let us write it.
  }
};

/** Drop every draft on this browser, so logging out never leaves work for the next person. */
export const clearAllConflictDrafts = (): void => {
  try {
    const doomed = Object.keys(localStorage).filter((name) =>
      name.startsWith("lf_draft_"),
    );
    for (const name of doomed) localStorage.removeItem(name);
  } catch {
    // Nothing to clean up if storage is unavailable.
  }
};
