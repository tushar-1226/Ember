/**
 * Ember for VS Code.
 *
 * Activation, commands, and disposal. Everything else lives in @ember-ai/core,
 * which is the whole point: the agent loop, the tools, the confinement and the
 * permission gate are the same code the terminal runs, so the two can't drift
 * into disagreeing about what Ember is allowed to do.
 *
 * What's genuinely different here is worth naming: edits go through the
 * editor's own APIs so they land in its undo stack, and approvals show VS
 * Code's diff viewer instead of a hand-drawn one.
 */

import * as vscode from "vscode";

import {
  clearCredentials,
  defaultLabel,
  loadConfig,
  saveConfig,
  startDeviceLogin,
  trustProject,
  waitForApproval,
} from "@ember-ai/core";

import { ProposalProvider } from "./approval.js";
import { ChatView } from "./chat.js";

export function activate(context: vscode.ExtensionContext): void {
  const proposals = new ProposalProvider();
  const chat = new ChatView(proposals);

  context.subscriptions.push(
    vscode.workspace.registerTextDocumentContentProvider(ProposalProvider.scheme, proposals),
    vscode.window.registerWebviewViewProvider(ChatView.viewId, chat, {
      // Keep the transcript when the panel is hidden. Losing a conversation to
      // clicking a different sidebar icon would be its own small betrayal.
      webviewOptions: { retainContextWhenHidden: true },
    }),
    { dispose: () => chat.dispose() },
  );

  context.subscriptions.push(
    vscode.commands.registerCommand("ember.focus", () => chat.reveal()),

    vscode.commands.registerCommand("ember.askAboutSelection", async () => {
      const editor = vscode.window.activeTextEditor;
      if (!editor || editor.selection.isEmpty) {
        vscode.window.showInformationMessage("Select some code first.");
        return;
      }

      const question = await vscode.window.showInputBox({
        prompt: "What about this code?",
        placeHolder: "explain it, find the bug, write a test…",
      });
      if (!question) return;

      // Sent as a fenced block with the file and line range, so the model can
      // find it again rather than working from a floating fragment.
      const selected = editor.document.getText(editor.selection);
      const relative = vscode.workspace.asRelativePath(editor.document.uri);
      const from = editor.selection.start.line + 1;
      const to = editor.selection.end.line + 1;
      const language = editor.document.languageId;

      chat.reveal();
      await chat.ask(
        `${question}\n\n${relative}:${from}-${to}\n\`\`\`${language}\n${selected}\n\`\`\``,
      );
    }),

    vscode.commands.registerCommand("ember.signIn", () => signIn()),

    vscode.commands.registerCommand("ember.signOut", async () => {
      await clearCredentials();
      vscode.window.showInformationMessage(
        "Signed out. The key is still listed under Settings on the web until you revoke it there.",
      );
    }),

    vscode.commands.registerCommand("ember.trustWorkspace", async () => {
      const folder = vscode.workspace.workspaceFolders?.[0];
      if (!folder) {
        vscode.window.showInformationMessage("Open a folder first.");
        return;
      }
      const confirmed = await vscode.window.showWarningMessage(
        `Let ${folder.name}'s .ember/settings.json grant Ember permissions?`,
        {
          modal: true,
          detail:
            "That file is committed to the repository, so this is a decision about code you may not have written. Reload the window afterwards for it to take effect.",
        },
        "Trust it",
      );
      if (confirmed !== "Trust it") return;

      await trustProject(folder.uri.fsPath);
      vscode.window.showInformationMessage(`Trusted ${folder.name}.`);
    }),
  );
}

/**
 * The device flow, driven from a progress notification.
 *
 * The code is shown in a modal the user can copy from, because the browser may
 * open on a different screen — or not at all, over SSH and in Remote
 * Containers, where the URL is the only thing that works.
 */
async function signIn(): Promise<void> {
  const config = await loadConfig();

  try {
    const request = await startDeviceLogin(config.apiUrl, `${defaultLabel()} (VS Code)`);

    void vscode.env.openExternal(vscode.Uri.parse(request.verification_url_complete));
    void vscode.window.showInformationMessage(
      `Confirm the code ${request.user_code} in your browser.`,
      "Copy code",
    ).then((choice) => {
      if (choice === "Copy code") void vscode.env.clipboard.writeText(request.user_code);
    });

    const credential = await vscode.window.withProgress(
      {
        location: vscode.ProgressLocation.Notification,
        title: `Ember: waiting for you to confirm ${request.user_code}…`,
        cancellable: true,
      },
      (_progress, token) => {
        const controller = new AbortController();
        token.onCancellationRequested(() => controller.abort());
        return waitForApproval(config.apiUrl, request, { signal: controller.signal });
      },
    );

    await saveConfig({ ...config, apiKey: credential.apiKey, userId: credential.userId });
    vscode.window.showInformationMessage("Ember connected. Open the chat to start.");
  } catch (e) {
    vscode.window.showErrorMessage(`Ember sign-in failed: ${(e as Error).message}`);
  }
}

export function deactivate(): void {
  // Subscriptions handle it; the connection closes with the ChatView.
}
