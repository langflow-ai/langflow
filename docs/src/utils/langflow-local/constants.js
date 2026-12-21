/** Port a local Langflow listens on by default. Langflow Desktop uses the same one. */
export const LANGFLOW_LOCAL_PORT = "7860";

export const LANGFLOW_LOCAL_BASE_URL = `http://localhost:${LANGFLOW_LOCAL_PORT}`;

/**
 * Public, read-only route. It needs no session, so a page on another origin
 * can read it, and unlike /api/v1/auto_login it creates nothing on the server.
 */
export const LANGFLOW_VERSION_PATH = "/api/v1/version";

export const LANGFLOW_PROBE_TIMEOUT_MS = 3000;

/** Langflow page that imports a flow from a URL after the reader confirms. */
export const LANGFLOW_IMPORT_PATH = "/import";

/** First Langflow release that serves `LANGFLOW_IMPORT_PATH`. */
export const LANGFLOW_IMPORT_MIN_VERSION = "1.15.0";
