export interface Agent {
  id: string;
  flow_name: string;
  display_name: string;
  tagline: string | null;
  description: string | null;
  /** Profile picture path, e.g. "People/People Avatar-01-05.svg". */
  avatar_picture: string | null;
  icon: string | null;
  gradient: string | null;
  greeting: string | null;
  starter_prompts: string[];
  pinned: boolean;
  hidden: boolean;
  has_profile: boolean;
  updated_at: string | null;
}

/** Partial persona update; `null` clears a field back to the flow's default. */
export interface AgentProfileUpdate {
  display_name?: string | null;
  tagline?: string | null;
  avatar_picture?: string | null;
  greeting?: string | null;
  starter_prompts?: string[];
  pinned?: boolean;
  hidden?: boolean;
}

export interface AgentHistoryMessage {
  id: string;
  sender: "User" | "Machine" | string;
  sender_name?: string;
  text: string;
  timestamp: string;
  session_id: string;
}
