/**
 * The last queued save per flow, shared by every editor instance.
 *
 * Memories and Traces unmount the canvas while its save can still be in flight
 * (or waiting on a transient-error retry). A queue owned by the canvas started
 * empty on return, so the next save went out on the same version token, won,
 * and the orphan's retry was then refused as a conflict with the user's own
 * edit. Keyed by flow so one flow's slow save never holds up another's.
 */
const saveQueueTails = new Map<string, Promise<void>>();

export const queueTail = (flowId: string): Promise<void> =>
  saveQueueTails.get(flowId) ?? Promise.resolve();

export function waitForSaveRequest<Result>(
  request: Promise<Result>,
  deadline?: number,
): Promise<Result | null> {
  if (deadline === undefined) return request;
  let timer: ReturnType<typeof setTimeout> | undefined;
  const expired = new Promise<null>((resolve) => {
    timer = setTimeout(() => resolve(null), Math.max(0, deadline - Date.now()));
  });
  return Promise.race([request, expired]).finally(() => clearTimeout(timer));
}

/** Runs task after the flow's queued saves, and holds every later save until it settles. */
export const runInSaveQueue = <T>(
  flowId: string,
  task: () => Promise<T>,
): Promise<T> => {
  const queued = queueTail(flowId).then(task);
  // Keep the tail fulfilled after a failed task so later edits still get a
  // chance to persist. The promise returned to the immediate caller retains
  // the original rejection while the shared barrier tracks settle.
  const tail = queued.then(
    () => undefined,
    () => undefined,
  );
  saveQueueTails.set(flowId, tail);
  void tail.then(() => {
    if (saveQueueTails.get(flowId) === tail) saveQueueTails.delete(flowId);
  });
  return queued;
};
