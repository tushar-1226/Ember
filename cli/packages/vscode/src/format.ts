/**
 * Turning tool activity into one line a person can read.
 *
 * Deliberately free of any vscode import, so it can be tested without an
 * extension host — these are the strings the user actually sees, and they
 * shouldn't only be checked by looking at them.
 */

import type { ToolOutcome } from "@ember-ai/core";

export function describeTool(name: string, input: Record<string, unknown>): string {
  const path = typeof input.path === "string" ? input.path : "";
  switch (name) {
    case "read_file":
      return `read ${path}`;
    case "list_dir":
      return `list ${path || "."}`;
    case "write_file":
      return `write ${path}`;
    case "edit_file":
      return `edit ${path}`;
    case "grep":
      return `grep /${String(input.pattern ?? "")}/`;
    case "glob":
      return `find ${String(input.pattern ?? "")}`;
    case "run_command":
      return String(input.command ?? "");
    default:
      return name;
  }
}

export function summarize(outcome: ToolOutcome): { glyph: string; detail: string } {
  // A declined call is not a failure — it's the gate working — so it gets its
  // own mark rather than being lumped in with errors.
  if ("error" in outcome) return { glyph: "–", detail: outcome.error };

  const trimmed = outcome.output.trim();
  if (trimmed.startsWith("Error:")) {
    return { glyph: "✗", detail: trimmed.slice(6).trim().split("\n")[0] ?? "failed" };
  }

  const exit = /^exit (\d+)/.exec(trimmed);
  if (exit) {
    const code = Number(exit[1]);
    return { glyph: code === 0 ? "✓" : "✗", detail: code === 0 ? "ok" : `exit ${code}` };
  }

  const lines = trimmed.split("\n").length;
  return { glyph: "✓", detail: lines > 1 ? `${lines} lines` : "" };
}
