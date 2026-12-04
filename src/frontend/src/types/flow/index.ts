import type { Edge, Node, ReactFlowJsonObject } from "@xyflow/react";
import type { BuildStatus } from "../../constants/enums";
import type { APIClassType, OutputFieldType } from "../api/index";

export type PaginatedFlowsType = {
  items: FlowType[];
  total: number;
  size: number;
  page: number;
  pages: number;
};

export type FlowType = {
  name: string;
  id: string;
  data: ReactFlowJsonObject<AllNodeType, EdgeType> | null;
  description: string;
  endpoint_name?: string | null;
  style?: FlowStyleType;
  is_component?: boolean;
  last_tested_version?: string;
  updated_at?: string;
  date_created?: string;
  parent?: string;
  folder?: string;
  user_id?: string;
  icon?: string;
  gradient?: string;
  tags?: string[];
  icon_bg_color?: string;
  folder_id?: string;
  webhook?: boolean;
  locked?: boolean | null;
  public?: boolean;
  access_type?: "PUBLIC" | "PRIVATE" | "PROTECTED";
  /** Identifies the graph version this object came from; sent back as a save precondition. */
  version_token?: string | null;
  /** The history revision `data` holds, when the flow history is on. */
  current_revision?: number | null;
  /** The flow's latest history revision, when the flow history is on. */
  latest_revision?: number | null;
  /**
   * Anonymous capabilities for this flow, returned only by the direct-link
   * endpoint (`GET /api/v1/flows/public_flow/{id}`). Authoritative over
   * `access_type`, which cannot express a canonical `AuthzShare(scope=public)`.
   */
  public_access?: PublicFlowAccess;
  mcp_enabled?: boolean;
  flow_type?: "workflow" | "agent";
  a2a_enabled?: boolean;
  a2a_card_overrides?: A2ACardOverrides | null;
  name_key?: string | null;
};

export type PublicFlowAccess = {
  can_read: boolean;
  can_execute: boolean;
};

export type A2ACardOverrides = {
  name?: string;
  description?: string;
  version?: string;
  tags?: string[];
  examples?: string[];
};

export type GenericNodeType = Node<NodeDataType, "genericNode">;
export type NoteNodeType = Node<NoteDataType, "noteNode">;

export type AllNodeType = GenericNodeType | NoteNodeType;
export type SetNodeType<T = "genericNode" | "noteNode"> =
  T extends "genericNode" ? GenericNodeType : NoteNodeType;

export type noteClassType = Pick<
  APIClassType,
  "description" | "display_name" | "documentation" | "tool_mode" | "frozen"
> & {
  template: {
    backgroundColor?: string;
    // biome-ignore lint/suspicious/noExplicitAny: legacy
    [key: string]: any;
  };
  outputs?: OutputFieldType[];
  i18n_key?: string;
};

export type NoteDataType = {
  showNode?: boolean;
  type: string;
  node: noteClassType;
  id: string;
};
export type NodeDataType = {
  showNode?: boolean;
  type: string;
  node: APIClassType;
  id: string;
  output_types?: string[];
  selected_output_type?: string;
  buildStatus?: BuildStatus;
  selected_output?: string;
  /** Transient flag: true while "Connect other models" mode is active */
  _connectionMode?: boolean;
};

export type EdgeType = Edge<EdgeDataType, "default">;

export type EdgeDataType = {
  sourceHandle: sourceHandleType;
  targetHandle: targetHandleType;
  /**
   * Passes one field of the source output instead of the whole output. It
   * sits beside the handles, not inside them, so handle and edge ids do not
   * change. The engine reads it in `lfx.graph.edge.field_mapping`.
   */
  fieldMapping?: EdgeFieldMapping;
};

/** One key (text) or list index (whole number; negative counts from the end). */
export type FieldPathSegment = string | number;

/** What a run does when the mapped field is missing from the source output. */
export type FieldMappingOnMissing = "error" | "default";

export type EdgeFieldMapping = {
  version: number;
  /** Never parsed from dotted text, so a key may contain dots or spaces. */
  path: FieldPathSegment[];
  onMissing?: FieldMappingOnMissing;
};

// FlowStyleType is the type of the style object that is used to style the
// Flow card with an emoji and a color.
export type FlowStyleType = {
  emoji: string;
  color: string;
  flow_id: string;
};

export type TweaksType = Array<
  {
    [key: string]: {
      output_key?: string;
    };
  } & FlowStyleType
>;

// right side
export type sourceHandleType = {
  baseClasses?: string[];
  dataType: string;
  id: string;
  output_types: string[];
  conditionalPath?: string | null;
  name: string;
};
//left side
export type targetHandleType = {
  inputTypes?: string[];
  output_types?: string[];
  type: string;
  fieldName: string;
  name?: string;
  id: string;
  proxy?: { field: string; id: string };
};
