/**
 * Asking the user, in an editor.
 *
 * The terminal draws its own diff because it has to. Here the editor already
 * has one, and it's better than anything a prompt could render: real syntax
 * highlighting, scrolling, the user's own settings. So an edit opens a diff tab
 * and the question is asked next to it.
 *
 * Every path returns "deny" on dismissal. A dialog closed with escape is not
 * approval, and that has to be true even when the close came from VS Code
 * reloading the window out from under us.
 */

import * as vscode from "vscode";

import type { ApprovalRequest, ApprovalResponse } from "@ember-ai/core";

/**
 * Holds the proposed contents of a file so VS Code's diff viewer can show them
 * against the real one. Registered as a read-only scheme because the right pane
 * is a proposal, not a file — editing it would be editing nothing.
 */
export class ProposalProvider implements vscode.TextDocumentContentProvider {
  static readonly scheme = "ember-proposed";

  private readonly proposals = new Map<string, string>();
  private readonly changed = new vscode.EventEmitter<vscode.Uri>();
  readonly onDidChange = this.changed.event;

  provideTextDocumentContent(uri: vscode.Uri): string {
    return this.proposals.get(uri.toString()) ?? "";
  }

  /** A uri for this proposal, named after the file so the diff tab reads right. */
  put(path: string, content: string): vscode.Uri {
    const uri = vscode.Uri.parse(`${ProposalProvider.scheme}:${path}`).with({
      query: String(Date.now()),
    });
    this.proposals.set(uri.toString(), content);
    this.changed.fire(uri);
    return uri;
  }

  forget(uri: vscode.Uri): void {
    this.proposals.delete(uri.toString());
  }
}

const RUN_IT = "Run it";
const ALLOW_SESSION = "Allow for this session";
const DECLINE = "Decline";

export function createApprover(
  proposals: ProposalProvider,
  root: string,
): (request: ApprovalRequest) => Promise<ApprovalResponse> {
  return async (request) => {
    if (request.preview) {
      return approveEdit(request, proposals, root);
    }

    const detail =
      request.tool === "run_command"
        ? request.subject
        : `${request.subject}\n\n${request.reason}`;

    const choice = await vscode.window.showWarningMessage(
      request.tool === "run_command" ? "Ember wants to run a command" : `Ember wants to ${request.tool}`,
      { modal: true, detail },
      RUN_IT,
      ALLOW_SESSION,
    );
    return toResponse(choice);
  };
}

async function approveEdit(
  request: ApprovalRequest,
  proposals: ProposalProvider,
  root: string,
): Promise<ApprovalResponse> {
  const preview = request.preview!;
  const absolute = vscode.Uri.file(`${root}/${preview.path}`);
  const proposed = proposals.put(preview.path, preview.after);

  // A non-modal notification, so the diff underneath stays readable and the
  // user can scroll it while deciding.
  const opened = vscode.commands.executeCommand(
    "vscode.diff",
    preview.before === "" ? vscode.Uri.parse(`${ProposalProvider.scheme}:(new file)`) : absolute,
    proposed,
    `${preview.path} — Ember's proposal`,
    { preview: true, preserveFocus: true },
  );

  try {
    await opened;
    const choice = await vscode.window.showInformationMessage(
      `Apply Ember's change to ${preview.path}?`,
      { modal: false },
      RUN_IT,
      ALLOW_SESSION,
      DECLINE,
    );
    return toResponse(choice);
  } finally {
    proposals.forget(proposed);
  }
}

function toResponse(choice: string | undefined): ApprovalResponse {
  if (choice === RUN_IT) return "once";
  if (choice === ALLOW_SESSION) return "session";
  // Undefined means dismissed. Silence is not consent.
  return "deny";
}
