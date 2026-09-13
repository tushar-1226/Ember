/**
 * The chat view: the only thing in the extension that holds state.
 *
 * It owns the session and forwards its events to the panel as messages. The
 * session is started lazily, on the first thing the user does, so installing
 * the extension doesn't open a connection to anything.
 */

import * as vscode from "vscode";

import { createApprover, ProposalProvider } from "./approval.js";
import { describeTool, summarize } from "./format.js";
import { createFileHost } from "./files.js";
import { NoWorkspace, NotSignedIn, startEditorSession, withProjectContext } from "./session.js";
import { chatHtml } from "./webview.js";

function nonce(): string {
  const alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789";
  return Array.from({ length: 32 }, () => alphabet[Math.floor(Math.random() * alphabet.length)]).join("");
}

export class ChatView implements vscode.WebviewViewProvider {
  static readonly viewId = "ember.chat";

  private view: vscode.WebviewView | undefined;
  private session: Awaited<ReturnType<typeof startEditorSession>> | undefined;
  private starting: Promise<void> | undefined;
  private busy = false;
  private sentFirst = false;
  /** Tool lines are posted before their result is known; this pairs them up. */
  private openTools = new Map<string, number>();

  constructor(private readonly proposals: ProposalProvider) {}

  resolveWebviewView(view: vscode.WebviewView): void {
    this.view = view;
    view.webview.options = { enableScripts: true };
    view.webview.html = chatHtml(nonce(), view.webview.cspSource);

    view.webview.onDidReceiveMessage(async (message: { type: string; text?: string }) => {
      if (message.type === "ready") {
        void this.ensureSession();
      } else if (message.type === "send" && message.text) {
        await this.ask(message.text);
      } else if (message.type === "cancel") {
        this.session?.connection.cancel();
      }
    });
  }

  private post(message: Record<string, unknown>): void {
    void this.view?.webview.postMessage(message);
  }

  private notice(text: string, tone: "info" | "warn" = "info"): void {
    this.post({ type: "notice", text, tone });
  }

  private setStatus(text: string, busy = false): void {
    this.busy = busy;
    this.post({ type: "status", text, busy });
  }

  /** Start the session once, and let every caller wait on the same attempt. */
  private ensureSession(): Promise<void> {
    if (this.session) return Promise.resolve();
    if (this.starting) return this.starting;

    this.starting = (async () => {
      try {
        const session = await startEditorSession({
          approve: createApprover(this.proposals, vscode.workspace.workspaceFolders?.[0]?.uri.fsPath ?? ""),
          files: createFileHost(),
          events: {
            text: (chunk) => this.post({ type: "stream", text: chunk }),
            toolCall: ({ id, name, input }) => {
              this.openTools.set(id, 1);
              this.post({ type: "tool", glyph: "·", label: describeTool(name, input), detail: "" });
            },
            toolResult: ({ id, name, outcome }) => {
              this.openTools.delete(id);
              const { glyph, detail } = summarize(outcome);
              this.post({ type: "tool", glyph, label: describeTool(name, {}) || name, detail });
            },
            memory: (memories) =>
              this.post({ type: "memory", items: memories.map((m) => m.content) }),
            contractGap: (missing) =>
              this.notice(`This server expects tools this version lacks (${missing.join(", ")}). Update the extension.`, "warn"),
            error: (message) => this.notice(message, "warn"),
            closed: ({ willRetry, reason }) => {
              if (willRetry) this.notice("Connection dropped; reconnecting…");
              else if (reason) this.notice(reason, "warn");
            },
          },
        });

        await session.connection.connect();
        this.session = session;

        this.setStatus(session.root.split("/").filter(Boolean).pop() ?? "ready");
        if (session.context) this.notice("Loaded EMBER.md");
        if (session.projectGrantsIgnored) {
          this.notice(
            "This project's .ember/settings.json asks for permissions. Run: Ember: Trust This Workspace's Settings",
            "warn",
          );
        }
      } catch (e) {
        this.starting = undefined;
        const message = (e as Error).message;
        this.setStatus("not connected");
        this.notice(message, "warn");

        if (e instanceof NotSignedIn) {
          const choice = await vscode.window.showWarningMessage(message, "Sign In");
          if (choice === "Sign In") await vscode.commands.executeCommand("ember.signIn");
        } else if (!(e instanceof NoWorkspace)) {
          vscode.window.showErrorMessage(`Ember: ${message}`);
        }
      }
    })();

    return this.starting;
  }

  /** Called by the "ask about selection" command as well as by the panel. */
  async ask(text: string): Promise<void> {
    await this.ensureSession();
    const session = this.session;
    if (!session || this.busy) return;

    this.post({ type: "user", text });
    this.setStatus("thinking — esc to interrupt", true);

    const message = this.sentFirst ? text : withProjectContext(text, session.context);
    this.sentFirst = true;

    const model = vscode.workspace.getConfiguration("ember").get<string>("model")?.trim();
    const result = await session.connection.ask(message, {
      thread_id: session.threadId,
      ...(model ? { model_key: model } : {}),
    });

    this.post({ type: "endTurn" });
    this.setStatus(session.root.split("/").filter(Boolean).pop() ?? "ready");

    if (result.cancelled) this.notice("Interrupted.");
    if (result.error) this.notice(result.error, "warn");
  }

  reveal(): void {
    void vscode.commands.executeCommand(`${ChatView.viewId}.focus`);
  }

  clear(): void {
    this.post({ type: "clear" });
  }

  dispose(): void {
    this.session?.connection.close();
  }
}
