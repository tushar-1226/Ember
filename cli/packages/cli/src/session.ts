/**
 * Starting a session: everything that has to be true before the first prompt.
 *
 * Kept out of the UI so that `ember -p` and the interactive app set themselves
 * up identically. A difference between "what the TUI does" and "what a piped
 * invocation does" is a bug waiting to be discovered by a script at 3am.
 */

import * as path from "node:path";

import {
  AgentConnection,
  PermissionEngine,
  ToolExecutor,
  buildPermissionEngine,
  findProjectRoot,
  loadConfig,
  loadProjectContext,
  type AgentEvents,
  type Approver,
  type Config,
} from "@ember-ai/core";

import { Api } from "./api.js";

export class NotSignedIn extends Error {
  constructor() {
    super("Not signed in. Run `ember login` to connect this machine.");
  }
}

export type Session = {
  config: Config;
  root: string;
  /** Standing instructions from EMBER.md, prepended to the first message. */
  context: string;
  connection: AgentConnection;
  executor: ToolExecutor;
  permissions: PermissionEngine;
  api: Api;
  threadId: string;
  /** A committed settings file wanted permissions this project isn't trusted for. */
  projectGrantsIgnored: boolean;
};

export type SessionOptions = {
  cwd: string;
  approve: Approver;
  events?: AgentEvents;
  /** Continue an existing thread rather than starting one. */
  threadId?: string;
};

function newThreadId(root: string): string {
  // Prefixed and dated so a thread is recognizable later in the web UI's list,
  // where it sits alongside conversations that came from a browser.
  const stamp = new Date().toISOString().slice(0, 10);
  return `cli-${path.basename(root)}-${stamp}-${Math.random().toString(36).slice(2, 8)}`;
}

export async function startSession(options: SessionOptions): Promise<Session> {
  const config = await loadConfig();
  if (!config.apiKey) throw new NotSignedIn();

  const root = await findProjectRoot(options.cwd);
  const [context, { engine, projectGrantsIgnored }] = await Promise.all([
    loadProjectContext(root),
    buildPermissionEngine(config, root),
  ]);

  const executor = await ToolExecutor.create({
    root,
    permissions: engine,
    approve: options.approve,
  });

  const connection = new AgentConnection({
    apiUrl: config.apiUrl,
    apiKey: config.apiKey,
    executor,
    events: options.events ?? {},
  });

  return {
    config,
    root,
    context,
    connection,
    executor,
    permissions: engine,
    api: new Api(config.apiUrl, config.apiKey),
    threadId: options.threadId ?? newThreadId(root),
    projectGrantsIgnored,
  };
}

/**
 * The first message of a session carries the project's standing instructions.
 * Sent as part of the message rather than as a separate turn so it costs
 * nothing extra and can't be answered on its own.
 */
export function withProjectContext(message: string, context: string): string {
  if (!context) return message;
  return (
    "--- PROJECT INSTRUCTIONS (from EMBER.md) ---\n" +
    `${context}\n` +
    "--- END PROJECT INSTRUCTIONS ---\n\n" +
    message
  );
}
