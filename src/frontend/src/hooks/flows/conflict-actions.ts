import { cloneDeep, pick } from "lodash";
import { api } from "@/controllers/API/api";
import { getURL } from "@/controllers/API/helpers/constants";
import useFlowConflictStore from "@/stores/flowConflictStore";
import useFlowStore from "@/stores/flowStore";
import useFlowsManagerStore from "@/stores/flowsManagerStore";
import useVersionPreviewStore from "@/stores/versionPreviewStore";
import type { FlowType, FlowVersionRead } from "@/types/flow";
import { type ConflictDraft, saveConflictDraft } from "@/utils/conflict-draft";
import { processFlows } from "@/utils/reactflowUtils";
import { editableDraftGraph } from "./editable-draft-graph";
import { flowSettingKeys, unchangedFlowSettings } from "./save-payload";
import { waitForSaveRequest } from "./save-queue";

/**
 * The two things every conflict path has to do, in one place.
 *
 * A refused save and a stale-version check reach the same two conclusions —
 * "take their version" or "raise the conflict" — and each had its own copy. The
 * copies had already drifted apart in error handling, which is how the adopt path
 * came to advance the baseline without moving the canvas with it.
 */

export const readFlowVersionState = async (
  flowId: string,
): Promise<FlowVersionRead | null> => {
  try {
    const response = await api.get<FlowVersionRead>(
      `${getURL("FLOWS")}/${flowId}/version-state`,
    );
    return response.data;
  } catch {
    // A check that cannot run must never block the action it was guarding.
    return null;
  }
};

/**
 * Move the canvas and the baseline to the server's version together.
 *
 * Never one without the other: advancing only the baseline leaves the stale graph
 * on screen looking like an unsaved edit, and the next autosave pushes it back
 * over the work this was meant to preserve.
 */
export const adoptServerVersion = (
  serverFlow: FlowType,
  preserveSettingsFrom?: FlowType,
): void => {
  const adopted = cloneDeep(serverFlow);
  processFlows([adopted]);
  const manager = useFlowsManagerStore.getState();
  const preview = useVersionPreviewStore.getState();
  const draft = useFlowStore.getState().currentFlow;
  manager.clearHistory(adopted.id);
  manager.setCurrentFlow(adopted);
  manager.setSavedFlow(adopted);
  if (
    preserveSettingsFrom &&
    draft?.id === adopted.id &&
    draft.version_token === preserveSettingsFrom.version_token
  ) {
    const unchanged = unchangedFlowSettings(draft, preserveSettingsFrom);
    const edited = flowSettingKeys.filter((key) => !unchanged.includes(key));
    if (edited.length) {
      useFlowStore
        .getState()
        .setCurrentFlow({ ...adopted, ...pick(draft, edited) });
    }
  }
  if (
    manager.currentFlowId === adopted.id &&
    preview.previewId !== null &&
    preview.previewNodes &&
    preview.previewEdges
  ) {
    useFlowStore.setState({
      nodes: preview.previewNodes,
      edges: preview.previewEdges,
    });
  }
};

export const fetchAndAdoptServerVersion = async (
  flowId: string,
): Promise<boolean> => {
  try {
    const fresh = await api.get<FlowType>(`${getURL("FLOWS")}/${flowId}`);
    adoptServerVersion(fresh.data);
    return true;
  } catch {
    return false;
  }
};

type ConflictAuthorship = {
  flowId: string;
  authorId: string | null;
  authorName: string | null;
  modifiedAt: string | null;
  expectedToken: string | null;
  currentToken: string | null;
  currentUserId: string | null;
};

export const registerConflictState = ({
  flowId,
  authorId,
  authorName,
  modifiedAt,
  expectedToken,
  currentToken,
  currentUserId,
  theirFlow = null,
}: ConflictAuthorship & { theirFlow?: FlowType | null }): void => {
  useFlowConflictStore.getState().setConflict({
    flowId,
    author: { id: authorId, username: authorName },
    isSelf: authorId !== null && authorId === currentUserId,
    modifiedAt,
    expectedToken,
    currentToken: theirFlow ? (theirFlow.version_token ?? null) : currentToken,
    theirFlow,
  });
  persistConflictDraft(flowId, expectedToken, currentUserId);
};

/**
 * Keep the stranded work somewhere a reload cannot take it.
 *
 * Here rather than in the save path because a refused save is only one of the ways
 * a conflict is found: the pre-run version check and a restored draft reach the
 * same state, and neither wrote a draft — so the work those two protected existed
 * in the tab and nowhere else. Once a conflict stands, ``saveFlow`` refuses to run
 * at all, so this is also the only place that can keep the draft current.
 */
export const persistConflictDraft = (
  flowId: string,
  builtOnToken: string | null,
  currentUserId: string | null,
): boolean => {
  const live = useFlowStore.getState();
  const liveFlow = live.currentFlow;
  if (liveFlow?.id !== flowId) return false;
  const baseline = useFlowsManagerStore.getState().currentFlow;
  const builtOn =
    baseline?.id === flowId &&
    builtOnToken !== null &&
    baseline.version_token === builtOnToken
      ? baseline.data
      : undefined;
  return saveConflictDraft(
    currentUserId,
    {
      ...liveFlow,
      data: { ...liveFlow.data, ...editableDraftGraph() },
    } as FlowType,
    builtOnToken,
    builtOn,
  );
};

/**
 * Put back the version a restored draft was built on as the baseline.
 *
 * A reload loads the server's newer version as the baseline. Left there, the
 * conflict dialog diffs the draft against it: the other person's changes show up
 * as mine, reversed, and overwriting erases them. The canvas is left alone; only
 * what the next diff and the next save compare against moves.
 */
export const reinstateDraftBaseline = (draft: ConflictDraft): void => {
  const baseline = useFlowsManagerStore.getState().currentFlow;
  if (!draft.baseData || baseline?.id !== draft.flowId) return;
  useFlowsManagerStore.setState({
    currentFlow: {
      ...baseline,
      data: cloneDeep(draft.baseData),
      version_token: draft.versionToken,
    },
  });
};

/** The flow as the server currently holds it, or null if it cannot be read. */
export const fetchServerFlow = async (
  flowId: string,
): Promise<FlowType | null> => {
  try {
    const fresh = await api.get<FlowType>(`${getURL("FLOWS")}/${flowId}`);
    return fresh.data;
  } catch {
    return null;
  }
};

let latestConflictRead = 0;

export const attachTheirFlow = async (
  flowId: string,
  deadline?: number,
): Promise<void> => {
  const { conflict, setTheirFlow } = useFlowConflictStore.getState();
  if (conflict?.flowId !== flowId) return;
  const read = ++latestConflictRead;
  const fresh = await waitForSaveRequest(fetchServerFlow(flowId), deadline);
  if (
    fresh &&
    read === latestConflictRead &&
    useFlowConflictStore.getState().conflict === conflict
  ) {
    setTheirFlow(fresh);
  }
};

/**
 * Re-registers a conflict after the flow moved again, tokens and all.
 *
 * ``registerConflictState`` deliberately keeps the first conflict for a flow so a
 * dialog someone is reading does not change author mid-sentence. A refused
 * overwrite is a case where the standing conflict is the problem: its token
 * is the one the server just rejected.
 */
export const refreshConflictState = (input: ConflictAuthorship): void => {
  const {
    flowId,
    authorId,
    authorName,
    modifiedAt,
    expectedToken,
    currentToken,
    currentUserId,
  } = input;
  useFlowConflictStore.getState().refreshConflict({
    flowId,
    author: { id: authorId, username: authorName },
    isSelf: authorId !== null && authorId === currentUserId,
    modifiedAt,
    expectedToken,
    currentToken,
    theirFlow: null,
  });
};
