import { cloneDeep } from "lodash";
import type { APITemplateType } from "@/types/api";
import type { AllNodeType, NodeDataType } from "@/types/flow";
import { type FlowChange, renderValue } from "@/utils/flow-diff";
import { sameValue } from "@/utils/stable-stringify";

/**
 * Field values that a model refresh rewrote, rather than a person.
 *
 * Opening a flow refreshes its model inputs, and that can replace a saved value (an
 * empty model becomes the first available one) without anybody touching it. Diffed
 * against the saved version, that rewrite read as "Your changes" in every conflict.
 * A change is dropped only while it still matches the rewrite exactly, so an edit
 * made on top of it, or a baseline that moved since, is always shown.
 */

type Rewrite = { before: string; after: string };

type RefreshChain = { nodeId: string; field: string; value: unknown };

const rewritesByFlow = new Map<string, Map<string, Rewrite>>();
const chainsByFlow = new Map<string, Map<string, RefreshChain>>();

const keyOf = (nodeId: string, fieldName: string) => `${nodeId}::${fieldName}`;

/** A refresh opening made, in the words the conflict dialog compares. */
export const recordLoadRewrite = (
  flowId: string | undefined,
  nodeId: string,
  before: APITemplateType,
  after: APITemplateType,
): void => {
  if (!flowId) return;
  const rewrites = rewritesByFlow.get(flowId) ?? new Map<string, Rewrite>();
  const names = new Set([...Object.keys(before), ...Object.keys(after)]);
  for (const name of names) {
    const from = renderValue(before[name]?.value);
    const to = renderValue(after[name]?.value);
    if (from !== to)
      rewrites.set(keyOf(nodeId, name), { before: from, after: to });
  }
  rewritesByFlow.set(flowId, rewrites);
};

/** A refresh of any origin: each field it moved now holds the value the refresh left. */
export const recordRefreshChain = (
  flowId: string | undefined,
  nodeId: string,
  before: APITemplateType,
  after: APITemplateType,
): void => {
  if (!flowId) return;
  const chains = chainsByFlow.get(flowId) ?? new Map<string, RefreshChain>();
  const names = new Set([...Object.keys(before), ...Object.keys(after)]);
  for (const name of names) {
    const to = after[name]?.value;
    if (sameValue(before[name]?.value, to)) continue;
    chains.set(keyOf(nodeId, name), {
      nodeId,
      field: name,
      value: cloneDeep(to),
    });
  }
  chainsByFlow.set(flowId, chains);
};

/**
 * Whether the field holds the value its last refresh left, with nothing else written to it since.
 * Whatever the field held before the refreshes, the person did not pick this value.
 */
export const reachedByRefreshes = (
  flowId: string,
  nodeId: string,
  fieldName: string,
  value: unknown,
): boolean => {
  const chain = chainsByFlow.get(flowId)?.get(keyOf(nodeId, fieldName));
  return !!chain && sameValue(chain.value, value);
};

/**
 * Ends each chain whose value the canvas no longer holds. Run it on every write of the canvas's
 * nodes, so a field moved away and back, by an edit or anything else, is not credited to a refresh.
 * A deleted node keeps its chains, as undoing the delete brings back the value the refresh left.
 */
export const endRefreshChains = (
  flowId: string | undefined,
  nodes: AllNodeType[],
) => {
  const chains = flowId ? chainsByFlow.get(flowId) : undefined;
  if (!chains?.size) return;
  for (const [key, chain] of chains) {
    const node = nodes.find(({ id }) => id === chain.nodeId);
    const template = (node?.data as NodeDataType | undefined)?.node?.template;
    if (node && !sameValue(template?.[chain.field]?.value, chain.value)) {
      chains.delete(key);
    }
  }
};

export const clearLoadRefreshes = (flowId?: string): void => {
  for (const records of [rewritesByFlow, chainsByFlow]) {
    if (flowId === undefined) records.clear();
    else records.delete(flowId);
  }
};

export const withoutLoadRefreshes = (
  flowId: string | null | undefined,
  changes: FlowChange[],
): FlowChange[] => {
  const rewrites = flowId ? rewritesByFlow.get(flowId) : undefined;
  if (!rewrites?.size) return changes;
  return changes.filter((change) => {
    if (!change.fieldName || !change.detail) return true;
    const rewrite = rewrites.get(keyOf(change.targetId, change.fieldName));
    return !(
      rewrite &&
      rewrite.before === change.detail.before &&
      rewrite.after === change.detail.after
    );
  });
};
