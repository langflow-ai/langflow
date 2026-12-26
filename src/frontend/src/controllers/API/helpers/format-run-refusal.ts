import i18n from "@/i18n";
import { extractApiErrorMessage } from "./extract-api-error-message";

// Codes a Playground user can hit and act on. Any other code shows the server's own message.
const RUN_REFUSAL_KEYS: Record<string, string> = {
  HITL_REQUIRES_BACKGROUND: "playground.runRefused.hitlRequiresBackground",
  FLOW_EXECUTE_FORBIDDEN: "playground.runRefused.flowExecuteForbidden",
  FLOW_NOT_FOUND: "playground.runRefused.flowNotFound",
  RATE_LIMITED: "playground.runRefused.rateLimited",
};

/**
 * Readable text for a refused run (`POST /api/v2/workflows` answered 4xx/5xx).
 * A known `detail.code` maps to its own sentence; otherwise the detail's message,
 * else a generic sentence naming the HTTP status.
 */
export function formatRunRefusal(status: number, detail: unknown): string {
  const generic = i18n.t("playground.runRefused.generic", { status });
  if (detail && typeof detail === "object" && !Array.isArray(detail)) {
    const { code, message } = detail as { code?: unknown; message?: unknown };
    const key = typeof code === "string" ? RUN_REFUSAL_KEYS[code] : undefined;
    if (key) return i18n.t(key);
    return typeof message === "string" && message.trim() ? message : generic;
  }
  const text = extractApiErrorMessage({ response: { data: { detail } } }, "");
  return text.trim() || generic;
}

/**
 * Readable text for an error thrown while starting a run: an HTTP refusal goes
 * through {@link formatRunRefusal}; a plain message is kept unless it is raw
 * JSON or markup; anything else gets a generic sentence.
 */
export function formatRunFailure(err: unknown): string {
  const response = (
    err as { response?: { status?: number; data?: { detail?: unknown } } }
  )?.response;
  if (response?.status) {
    return formatRunRefusal(response.status, response.data?.detail);
  }
  const message = (err as { message?: unknown })?.message;
  const text = typeof message === "string" ? message.trim() : "";
  return text && !/^[{[<]/.test(text) ? text : i18n.t("playground.runFailed");
}
