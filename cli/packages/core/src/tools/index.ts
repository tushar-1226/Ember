/**
 * The executor: everything between "the server asked for a tool" and "here is
 * what happened".
 *
 * Three things happen in order, and the order is the point.
 *
 *   1. Validate    the model chose these arguments; they may be nonsense
 *   2. Confine     resolve every path inside the project, or refuse
 *   3. Ask         run the permission gate, and the user if it says so
 *
 * Only then does anything touch the disk. Doing confinement before approval
 * also means a prompt never shows the user a tidy relative path for a call that
 * would actually have written outside their project.
 */

import * as path from "node:path";

import { IgnoreRules, PathEscapeError, relativize, resolveInProject } from "../project.js";
import { PermissionEngine, subjectOf } from "../permissions.js";
import { isToolName, type ToolName } from "../protocol.js";
import { editFile, listDir, readFile, writeFile } from "./fs.js";
import { nodeFileHost, type FileHost } from "./host.js";
import { glob, grep } from "./search.js";
import { DEFAULT_TIMEOUT_MS, formatCommandResult, runCommand } from "./shell.js";

export type ToolOutcome = { output: string } | { error: string };

export type ApprovalRequest = {
  tool: ToolName;
  /** What the rule matched on: a path, a glob, or the command line. */
  subject: string;
  input: Record<string, unknown>;
  /** Why approval is being asked for, in words meant for a person. */
  reason: string;
  /**
   * The file this would change and its proposed contents, when the tool is an
   * edit. Lets a caller show a diff instead of a yes/no with no detail.
   */
  preview?: { path: string; before: string; after: string };
};

export type ApprovalResponse = "once" | "session" | "deny";

/**
 * Asks the user. A caller that can't ask (a non-interactive run, say) should
 * return "deny" — never "once". Silence is not consent.
 */
export type Approver = (request: ApprovalRequest) => Promise<ApprovalResponse>;

export type ExecutorOptions = {
  root: string;
  permissions: PermissionEngine;
  approve: Approver;
  ignore?: IgnoreRules;
  /**
   * Where file contents come from and go to. Defaults to the disk; an editor
   * supplies its own so edits land in the same undo stack as the user's own.
   */
  files?: FileHost;
};

function str(input: Record<string, unknown>, key: string): string | undefined {
  const value = input[key];
  return typeof value === "string" ? value : undefined;
}

function num(input: Record<string, unknown>, key: string): number | undefined {
  const value = input[key];
  if (typeof value === "number" && Number.isFinite(value)) return value;
  if (typeof value === "string" && value.trim() !== "" && Number.isFinite(Number(value))) {
    return Number(value);
  }
  return undefined;
}

function bool(input: Record<string, unknown>, key: string): boolean {
  return input[key] === true || input[key] === "true";
}

/**
 * Normalize a model-supplied path before a rule is matched against it, so
 * `./src/x`, `src//x` and `src/x` are all the same subject. Without this a rule
 * saying `deny: write_file(src/**)` is trivially sidestepped.
 */
function normalizeSubjectPath(raw: string): string {
  const normalized = path.posix.normalize(raw.split(path.sep).join("/"));
  return normalized.replace(/^\.\//, "").replace(/\/+$/, "") || ".";
}

export class ToolExecutor {
  private readonly root: string;
  private readonly permissions: PermissionEngine;
  private readonly approve: Approver;
  private readonly files: FileHost;
  private ignore: IgnoreRules;

  constructor(options: ExecutorOptions) {
    this.root = options.root;
    this.permissions = options.permissions;
    this.approve = options.approve;
    this.files = options.files ?? nodeFileHost;
    this.ignore = options.ignore ?? new IgnoreRules();
  }

  static async create(options: Omit<ExecutorOptions, "ignore">): Promise<ToolExecutor> {
    return new ToolExecutor({ ...options, ignore: await IgnoreRules.load(options.root) });
  }

  async execute(
    name: string,
    rawInput: Record<string, unknown>,
    signal?: AbortSignal,
  ): Promise<ToolOutcome> {
    if (!isToolName(name)) {
      return { error: `${name} isn't a tool this client implements.` };
    }

    const input = { ...rawInput };
    // Normalize before the gate sees it, not after.
    const pathArg = str(input, "path");
    if (pathArg !== undefined) input.path = normalizeSubjectPath(pathArg);

    const subject = subjectOf(name, input);
    const verdict = this.permissions.decide(name, input);

    if (verdict.decision === "deny") {
      return { error: verdict.reason };
    }

    if (verdict.decision === "ask") {
      const request: ApprovalRequest = { tool: name, subject, input, reason: verdict.reason };
      const preview = await this.previewOf(name, input);
      if (preview) request.preview = preview;

      const answer = await this.approve(request);
      if (answer === "deny") {
        return { error: "the user declined this. Ask what they would prefer instead." };
      }
      if (answer === "session") this.permissions.allowForSession(name, subject);
    }

    try {
      return { output: await this.run(name, input, signal) };
    } catch (e) {
      if (e instanceof PathEscapeError) {
        return { error: `${e.message}. Everything must stay inside the project.` };
      }
      return { error: (e as Error).message };
    }
  }

  /** The before/after a caller needs to render a diff at the approval prompt. */
  private async previewOf(
    tool: ToolName,
    input: Record<string, unknown>,
  ): Promise<ApprovalRequest["preview"] | undefined> {
    if (tool !== "write_file" && tool !== "edit_file") return undefined;
    const rel = str(input, "path");
    if (rel === undefined) return undefined;

    let target: string;
    try {
      target = await resolveInProject(this.root, rel);
    } catch {
      return undefined; // The escape is reported properly by execute().
    }

    const before = await this.files
      .read(target)
      .then((buffer) => buffer.toString("utf8"))
      .catch(() => "");

    if (tool === "write_file") {
      return { path: rel, before, after: str(input, "content") ?? "" };
    }

    const oldText = str(input, "old");
    const newText = str(input, "new");
    if (oldText === undefined || newText === undefined || !before.includes(oldText)) {
      return undefined;
    }
    const after = bool(input, "replace_all")
      ? before.split(oldText).join(newText)
      : before.replace(oldText, newText);
    return { path: rel, before, after };
  }

  private async run(
    tool: ToolName,
    input: Record<string, unknown>,
    signal?: AbortSignal,
  ): Promise<string> {
    switch (tool) {
      case "list_dir": {
        const target = await resolveInProject(this.root, str(input, "path") ?? ".");
        return listDir(this.root, target, this.ignore);
      }

      case "read_file": {
        const rel = str(input, "path");
        if (rel === undefined) return "Error: read_file needs a `path`.";
        const target = await resolveInProject(this.root, rel);
        return readFile(this.root, target, this.files, num(input, "offset"), num(input, "limit"));
      }

      case "write_file": {
        const rel = str(input, "path");
        const content = str(input, "content");
        if (rel === undefined) return "Error: write_file needs a `path`.";
        if (content === undefined) {
          return "Error: write_file needs `content`. To empty a file, pass an empty string.";
        }
        const target = await resolveInProject(this.root, rel);
        return writeFile(this.root, target, content, this.files);
      }

      case "edit_file": {
        const rel = str(input, "path");
        const oldText = str(input, "old");
        const newText = str(input, "new");
        if (rel === undefined) return "Error: edit_file needs a `path`.";
        if (oldText === undefined || newText === undefined) {
          return "Error: edit_file needs both `old` and `new`.";
        }
        const target = await resolveInProject(this.root, rel);
        return editFile(this.root, target, oldText, newText, bool(input, "replace_all"), this.files);
      }

      case "grep": {
        const pattern = str(input, "pattern");
        if (pattern === undefined) return "Error: grep needs a `pattern`.";
        const target = await resolveInProject(this.root, str(input, "path") ?? ".");
        return grep(this.root, target, this.ignore, {
          pattern,
          caseInsensitive: bool(input, "case_insensitive"),
          glob: str(input, "glob"),
          maxResults: num(input, "max_results") ?? 100,
        });
      }

      case "glob": {
        const pattern = str(input, "pattern");
        if (pattern === undefined) return "Error: glob needs a `pattern`.";
        const target = await resolveInProject(this.root, str(input, "path") ?? ".");
        return glob(this.root, target, this.ignore, pattern);
      }

      case "run_command": {
        const command = str(input, "command");
        if (command === undefined || command.trim() === "") {
          return "Error: run_command needs a `command`.";
        }
        const timeoutMs = (num(input, "timeout") ?? DEFAULT_TIMEOUT_MS / 1000) * 1000;
        const result = await runCommand(this.root, command, timeoutMs, signal);
        return formatCommandResult(result, timeoutMs);
      }
    }
  }

  /** For display: where the agent is working. */
  get projectRoot(): string {
    return this.root;
  }

  describePath(absolute: string): string {
    return relativize(this.root, absolute);
  }
}
