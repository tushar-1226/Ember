/**
 * The wire contract for /agent/ws.
 *
 * This mirrors backend/agent/client_tools.py and backend/agent/ws_session.py.
 * The server publishes the same thing at GET /agent/tools, and the handshake
 * refuses a version mismatch rather than letting a drifted client fail three
 * frames into a turn, where it reads as a model problem.
 */

export const PROTOCOL_VERSION = 1;

// --- Client -> server -------------------------------------------------------

export type AuthFrame = {
  type: "auth";
  token: string;
  protocol: number;
};

export type UserMessageFrame = {
  type: "user_message";
  message: string;
  thread_id?: string;
  model_key?: string;
  temporary?: boolean;
  project_id?: string;
  enable_web_search?: boolean;
  /** Answer as Ember stood on this date (YYYY-MM-DD) rather than today. */
  as_of?: string;
};

export type ToolResultFrame = {
  type: "tool_result";
  id: string;
  output?: string;
  /** A refusal or failure. Still a result — the model reads it and adapts. */
  error?: string;
};

export type CancelFrame = { type: "cancel" };
export type PingFrame = { type: "ping" };

export type ClientFrame =
  | AuthFrame
  | UserMessageFrame
  | ToolResultFrame
  | CancelFrame
  | PingFrame;

// --- Server -> client -------------------------------------------------------

export type ToolManifestEntry = {
  name: string;
  description: string;
  mutates: boolean;
  parameters: Record<string, unknown>;
};

export type ReadyFrame = {
  type: "ready";
  protocol: number;
  user_id: string;
  tools: ToolManifestEntry[];
};

export type TextFrame = { type: "text"; text: string; thread_id?: string };
export type ToolStartFrame = { type: "tool_start"; name: string; input?: unknown };
export type ToolEndFrame = { type: "tool_end"; name: string };
export type ToolCallFrame = {
  type: "tool_call";
  id: string;
  name: string;
  input: Record<string, unknown>;
};

export type UsedMemory = {
  id: string;
  memory_type: string;
  content: string;
  timestamp: string | null;
  session_id: string | null;
};

export type MemoryUsedFrame = { type: "memory_used"; memories: UsedMemory[] };
export type DoneFrame = {
  type: "done";
  tokens_in?: number;
  tokens_out?: number;
  thread_id?: string;
};
export type CancelledFrame = { type: "cancelled"; thread_id?: string };
export type ErrorFrame = { type: "error"; message: string };
export type PongFrame = { type: "pong" };

export type ServerFrame =
  | ReadyFrame
  | TextFrame
  | ToolStartFrame
  | ToolEndFrame
  | ToolCallFrame
  | MemoryUsedFrame
  | DoneFrame
  | CancelledFrame
  | ErrorFrame
  | PongFrame;

/**
 * Close codes the server uses to refuse a connection. They're in the private
 * 4000-4999 range, so a close in that range is a decision, not a network fault
 * — worth distinguishing when deciding whether to reconnect.
 */
export const CLOSE_UNAUTHORIZED = 4401;
export const CLOSE_PROTOCOL_MISMATCH = 4426;

// --- Tools ------------------------------------------------------------------

export const TOOL_NAMES = [
  "list_dir",
  "read_file",
  "write_file",
  "edit_file",
  "grep",
  "glob",
  "run_command",
] as const;

export type ToolName = (typeof TOOL_NAMES)[number];

export function isToolName(name: string): name is ToolName {
  return (TOOL_NAMES as readonly string[]).includes(name);
}
