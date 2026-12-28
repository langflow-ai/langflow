/** Agent input whose edges are the wired tools. */
export const AGENT_TOOLS_FIELD = "tools";

export const TOOLS_METADATA_FIELD = "tools_metadata";

export const TOOL_CATALOG_FIELD = "tool_catalog";

/** Categories holding user code; catalog rows store a component type, never code. */
export const EXCLUDED_CATEGORIES = new Set([
  "custom_component",
  "saved_components",
]);

/** Building a whole Agent as one catalog tool is out of scope. */
export const EXCLUDED_COMPONENT_TYPES = new Set(["Agent"]);

/** Template keys that never become catalog settings. */
export const NON_SETTING_FIELDS = new Set([
  "code",
  "_type",
  TOOLS_METADATA_FIELD,
]);

// The attach request must not match the Agent's node id: usePostTemplateValue
// checks that id for outdated code and drops responses older than the node.
export const ATTACH_NODE_ID_SUFFIX = "::tool_catalog";

/** Extra attempts for a 5xx or dropped attach request; 4xx never retries. */
export const ATTACH_MAX_RETRIES = 2;

/** Picker search ranks, best first; a score of 0 hides the tool. */
export const PICKER_MATCH_SCORE = {
  nameExact: 1,
  namePrefix: 0.8,
  nameWordStart: 0.7,
  nameContains: 0.6,
  nameAllWords: 0.4,
  descriptionContains: 0.2,
  anyAllWords: 0.1,
  none: 0,
} as const;
