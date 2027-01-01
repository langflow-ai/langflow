import { useCallback } from "react";
import {
  type Blocker,
  type BlockerFunction,
  useBlocker,
} from "react-router-dom";
import { changesOnlyPinnedRun } from "../run-link";

/**
 * The flow page's guard against leaving with unsaved changes or a running
 * build. While `guardLeaving` is true it blocks every navigation except one
 * that changes only the pinned run in `?run=`: pinning a run in the run
 * inspector neither leaves the flow nor edits it, so it must not ask to save
 * or stop a build.
 */
export function useFlowLeaveBlocker(guardLeaving: boolean): Blocker {
  const shouldBlock = useCallback<BlockerFunction>(
    ({ currentLocation, nextLocation }) =>
      guardLeaving && !changesOnlyPinnedRun(currentLocation, nextLocation),
    [guardLeaving],
  );
  return useBlocker(shouldBlock);
}
