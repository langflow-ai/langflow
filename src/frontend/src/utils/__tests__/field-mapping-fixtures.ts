/**
 * A small canvas for field mapping tests: a Webhook whose Data output feeds a
 * Send SMS component. Shared by the utility, store, and component tests.
 */
import type {
  AllNodeType,
  EdgeFieldMapping,
  EdgeType,
  sourceHandleType,
  targetHandleType,
} from "@/types/flow";
import type { FlowPoolType } from "@/types/zustand/flow";
import { scapedJSONStringfy } from "@/utils/reactflowUtils";

export const SOURCE_ID = "Webhook-abc";
export const TARGET_ID = "SendSms-xyz";

const field = (spec: Record<string, unknown>) => ({
  required: false,
  list: false,
  show: true,
  readonly: false,
  advanced: false,
  value: "",
  ...spec,
});

/** Inputs of the Send SMS component, by field name. */
export const TARGET_FIELDS = {
  to_number: field({
    type: "str",
    display_name: "To number",
    input_types: ["Message"],
  }),
  retries: field({ type: "int", display_name: "Retries", value: 0 }),
  /** A plain text field: no handle of its own, and empty input types. */
  recipient: field({ type: "str", display_name: "Recipient", input_types: [] }),
  urgent: field({ type: "bool", display_name: "Urgent", value: false }),
  api_key: field({
    type: "str",
    display_name: "API key",
    password: true,
    input_types: ["Message"],
  }),
  payload: field({
    type: "other",
    display_name: "Payload",
    input_types: ["Data", "JSON"],
  }),
  sender: field({
    type: "str",
    display_name: "Sender",
    input_types: ["Message"],
    load_from_db: true,
    value: "SMS_SENDER",
  }),
} as const;

export type TargetFieldName = keyof typeof TARGET_FIELDS;

export const sourceNode = (
  output: Record<string, unknown> = {},
  template: Record<string, unknown> = { _type: "Component" },
): AllNodeType =>
  ({
    id: SOURCE_ID,
    type: "genericNode",
    position: { x: 0, y: 0 },
    data: {
      id: SOURCE_ID,
      type: "Webhook",
      node: {
        display_name: "Webhook",
        description: "",
        documentation: "",
        template,
        outputs: [
          {
            name: "output_data",
            display_name: "Data",
            types: ["Data"],
            selected: "Data",
            ...output,
          },
        ],
      },
    },
  }) as unknown as AllNodeType;

export const targetNode = (
  overrides: { tool_mode?: boolean } = {},
): AllNodeType =>
  ({
    id: TARGET_ID,
    type: "genericNode",
    position: { x: 400, y: 0 },
    data: {
      id: TARGET_ID,
      type: "SendSms",
      node: {
        display_name: "Send SMS",
        description: "",
        documentation: "",
        template: { _type: "Component", ...TARGET_FIELDS },
        outputs: [],
        ...overrides,
      },
    },
  }) as unknown as AllNodeType;

export const SOURCE_HANDLE: sourceHandleType = {
  dataType: "Webhook",
  id: SOURCE_ID,
  name: "output_data",
  output_types: ["Data"],
};

export const targetHandleFor = (
  fieldName: TargetFieldName,
): targetHandleType => {
  const spec = TARGET_FIELDS[fieldName] as unknown as {
    type: string;
    input_types?: string[];
  };
  return {
    fieldName,
    id: TARGET_ID,
    inputTypes: spec.input_types,
    type: spec.type,
  };
};

export const connectionTo = (fieldName: TargetFieldName = "to_number") => ({
  source: SOURCE_ID,
  sourceHandle: scapedJSONStringfy(SOURCE_HANDLE),
  target: TARGET_ID,
  targetHandle: scapedJSONStringfy(targetHandleFor(fieldName)),
});

export const mappedEdge = (
  fieldName: TargetFieldName = "to_number",
  /** Null for an edge that passes the whole output. */
  fieldMapping: EdgeFieldMapping | null = {
    version: 1,
    path: ["payload", "data", "from"],
    onMissing: "error",
  },
  id = "edge-1",
): EdgeType =>
  ({
    id,
    ...connectionTo(fieldName),
    data: {
      sourceHandle: SOURCE_HANDLE,
      targetHandle: targetHandleFor(fieldName),
      ...(fieldMapping && { fieldMapping }),
    },
  }) as EdgeType;

/** A trigger event shaped like a Twilio webhook delivery. */
export const SAMPLE_EVENT = {
  payload: {
    data: { from: "+15551234", to: "+15559876", body: "hi", count: "3" },
    items: [{ id: "first" }, { id: "last" }],
  },
};

export const flowPoolWith = (
  message: unknown,
  extra: Record<string, unknown> = {},
): FlowPoolType =>
  ({
    [SOURCE_ID]: [
      {
        id: SOURCE_ID,
        valid: true,
        data: {
          outputs: { output_data: { message, type: "object", ...extra } },
        },
      },
    ],
  }) as unknown as FlowPoolType;
