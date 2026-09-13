/**
 * Starting a session inside the editor.
 *
 * The same shape as the CLI's session.ts, which is the point of having a shared
 * core: the connection, the executor, the permission gate and the EMBER.md
 * loading are identical, and only the two host-specific pieces differ — where
 * file contents come from, and how the user is asked.
 */

import * as vscode from "vscode";

import {
  AgentConnection,
  ToolExecutor,
  buildPermissionEngine,
  findProjectRoot,
  loadConfig,
  loadProjectContext,
  type AgentEvents,
  type Approver,
  type FileHost,
} from "@ember-ai/core";

export class NotSignedIn extends Error {
  constructor() {
    super("Not signed in. Run: Ember: Sign In");
  }
}

export class NoWorkspace extends Error {
  constructor() {
    super("Open a folder first — Ember works on a project.");
  }
}

export type EditorSession = {
  root: string;
  context: string;
  connection: AgentConnection;
  threadId: string;
  projectGrantsIgnored: boolean;
};

export async function startEditorSession(options: {
  approve: Approver;
  files: FileHost;
  events: AgentEvents;
}): Promise<EditorSession> {
  const folder = vscode.workspace.workspaceFolders?.[0];
  if (!folder) throw new NoWorkspace();

  const config = await loadConfig();
  // The setting wins when set, so a workspace can point at a different backend
  // without touching the machine-wide credential file.
  const configured = vscode.workspace.getConfiguration("ember").get<string>("apiUrl")?.trim();
  const apiUrl = configured || config.apiUrl;

  if (!config.apiKey) throw new NotSignedIn();

  const root = await findProjectRoot(folder.uri.fsPath);
  const [context, { engine, projectGrantsIgnored }] = await Promise.all([
    loadProjectContext(root),
    buildPermissionEngine(config, root),
  ]);

  const executor = await ToolExecutor.create({
    root,
    permissions: engine,
    approve: options.approve,
    files: options.files,
  });

  const connection = new AgentConnection({
    apiUrl,
    apiKey: config.apiKey,
    executor,
    events: options.events,
  });

  const stamp = new Date().toISOString().slice(0, 10);
  return {
    root,
    context,
    connection,
    threadId: `vscode-${folder.name}-${stamp}-${Math.random().toString(36).slice(2, 8)}`,
    projectGrantsIgnored,
  };
}

/** The first message of a session carries the project's standing instructions. */
export function withProjectContext(message: string, context: string): string {
  if (!context) return message;
  return (
    "--- PROJECT INSTRUCTIONS (from EMBER.md) ---\n" +
    `${context}\n` +
    "--- END PROJECT INSTRUCTIONS ---\n\n" +
    message
  );
}
