/**
 * File access that goes through the editor, not around it.
 *
 * Two things go wrong if an agent writes straight to disk inside VS Code. A
 * file with unsaved changes has contents the disk doesn't know about, so the
 * agent reads a stale version and then overwrites the user's work. And a write
 * that bypasses the editor doesn't enter its undo stack, so the one thing
 * everybody reaches for when an edit goes wrong — ctrl-z — does nothing.
 *
 * Routing through TextDocument and WorkspaceEdit fixes both. An Ember edit
 * becomes indistinguishable from one the user typed: same buffer, same undo,
 * same dirty marker, same "do you want to save?" on close.
 */

import * as vscode from "vscode";

import type { FileHost } from "@ember-ai/core";

/** Documents are kept unsaved on purpose; see applyEdit below. */
export function createFileHost(): FileHost {
  return {
    async read(absolutePath: string): Promise<Buffer> {
      const uri = vscode.Uri.file(absolutePath);

      // An open document is the truth, saved or not. Only fall back to disk for
      // files nothing has opened.
      const open = vscode.workspace.textDocuments.find(
        (document) => document.uri.fsPath === absolutePath && !document.isClosed,
      );
      if (open) return Buffer.from(open.getText(), "utf8");

      const bytes = await vscode.workspace.fs.readFile(uri);
      return Buffer.from(bytes);
    },

    async write(absolutePath: string, content: string): Promise<void> {
      await applyEdit(absolutePath, content);
    },
  };
}

async function applyEdit(absolutePath: string, content: string): Promise<void> {
  const uri = vscode.Uri.file(absolutePath);
  const edit = new vscode.WorkspaceEdit();

  const exists = await vscode.workspace.fs.stat(uri).then(
    () => true,
    () => false,
  );

  if (!exists) {
    // createFile with contents is one undoable step; creating then editing is
    // two, and ctrl-z would leave an empty file behind.
    edit.createFile(uri, { overwrite: false, contents: Buffer.from(content, "utf8") });
    if (!(await vscode.workspace.applyEdit(edit))) {
      throw new Error(`couldn't create ${absolutePath}`);
    }
    return;
  }

  const document = await vscode.workspace.openTextDocument(uri);
  const whole = new vscode.Range(
    document.positionAt(0),
    document.positionAt(document.getText().length),
  );
  edit.replace(uri, whole, content);

  if (!(await vscode.workspace.applyEdit(edit))) {
    throw new Error(`couldn't edit ${absolutePath}`);
  }

  // Left dirty deliberately. The change is visible, reviewable and undoable
  // before it becomes permanent — saving on the agent's behalf would take that
  // choice away, and VS Code's own autosave setting still applies if the user
  // wants it gone.
}
