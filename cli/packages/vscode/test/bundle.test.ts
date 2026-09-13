/**
 * The bundle actually loads and exports what VS Code will look for.
 *
 * This is the failure nothing else would catch: every unit test can pass, the
 * .vsix can package cleanly, and the extension can still be dead on arrival
 * because the bundle throws at load or exports the wrong shape. VS Code reports
 * that as a one-line "couldn't activate" and nothing else.
 *
 * `vscode` isn't a real package — the host injects it — so it's stubbed here
 * with just enough surface for the module to reach the end of its top level.
 */

import assert from "node:assert/strict";
import { createRequire } from "node:module";
import Module from "node:module";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, test } from "node:test";

const here = path.dirname(fileURLToPath(import.meta.url));
const BUNDLE = path.join(here, "..", "dist", "extension.js");

const registered: string[] = [];

const vscodeStub = {
  commands: {
    registerCommand: (name: string) => {
      registered.push(name);
      return { dispose() {} };
    },
    executeCommand: async () => undefined,
  },
  window: {
    registerWebviewViewProvider: () => ({ dispose() {} }),
    showInformationMessage: async () => undefined,
    showWarningMessage: async () => undefined,
    showErrorMessage: async () => undefined,
    showInputBox: async () => undefined,
    withProgress: async () => undefined,
    get activeTextEditor() {
      return undefined;
    },
  },
  workspace: {
    registerTextDocumentContentProvider: () => ({ dispose() {} }),
    getConfiguration: () => ({ get: () => "" }),
    workspaceFolders: undefined,
    textDocuments: [],
    fs: {},
    asRelativePath: (p: string) => p,
  },
  EventEmitter: class {
    event = () => ({ dispose() {} });
    fire() {}
  },
  Uri: { file: (p: string) => ({ fsPath: p }), parse: (s: string) => ({ toString: () => s }) },
  Range: class {},
  WorkspaceEdit: class {},
  ProgressLocation: { Notification: 15 },
  env: { openExternal: async () => true, clipboard: { writeText: async () => {} } },
};

// Intercept `require("vscode")` the way the extension host does.
const originalLoad = (Module as unknown as { _load(...args: unknown[]): unknown })._load;
(Module as unknown as { _load(...args: unknown[]): unknown })._load = function (
  request: unknown,
  ...rest: unknown[]
) {
  if (request === "vscode") return vscodeStub;
  return originalLoad.call(this, request, ...rest);
} as never;

const require_ = createRequire(import.meta.url);

describe("the built extension", () => {
  test("loads without throwing", () => {
    assert.doesNotThrow(() => require_(BUNDLE));
  });

  test("exports the entry points VS Code calls", () => {
    const extension = require_(BUNDLE) as Record<string, unknown>;
    assert.equal(typeof extension.activate, "function", "no activate export");
    assert.equal(typeof extension.deactivate, "function", "no deactivate export");
  });

  test("activating registers every command the manifest promises", () => {
    // A command in package.json with no handler shows up in the palette and
    // fails when chosen, which is worse than not being there at all.
    const extension = require_(BUNDLE) as { activate(context: unknown): void };
    registered.length = 0;
    extension.activate({ subscriptions: [] });

    const manifest = require_(path.join(here, "..", "package.json")) as {
      contributes: { commands: { command: string }[] };
    };
    const promised = manifest.contributes.commands.map((c) => c.command);

    for (const command of promised) {
      assert.ok(registered.includes(command), `${command} is contributed but never registered`);
    }
  });
});
