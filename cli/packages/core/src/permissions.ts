/**
 * What the agent is allowed to do on this machine.
 *
 * The backend's sandbox tools carry a blocklist of catastrophic shell patterns.
 * That's adequate for a throwaway server-side workspace and nowhere near
 * adequate here, where the tools act on someone's real checkout. So the primary
 * control is an approval gate the user answers, and the blocklist survives only
 * as a last net under it.
 *
 * A decision is reached in this order, first match wins:
 *
 *   1. HARD_DENY        catastrophic and irreversible; not configurable
 *   2. user deny        .ember/settings.json
 *   3. user ask
 *   4. user allow
 *   5. SENSITIVE        secret-shaped paths; ask rather than refuse, because
 *                       it's the user's machine and sometimes .env is the file
 *                       you actually meant
 *   6. tool default     reads allow, anything that writes or runs asks
 */

import { globToRegExp } from "./project.js";
import { isToolName, type ToolName } from "./protocol.js";

export type Decision = "allow" | "ask" | "deny";

export type Verdict = {
  decision: Decision;
  /** Shown to the user when a call is refused or queued for approval. */
  reason: string;
};

/**
 * Commands with no legitimate use and no undo. Deliberately tiny: everything
 * arguable belongs in the settings file where a user can argue with it.
 */
export const HARD_DENY: { pattern: RegExp; reason: string }[] = [
  { pattern: /\brm\s+(-[a-zA-Z]*\s+)*-?[a-zA-Z]*[rf][a-zA-Z]*\s+\/(\s|$|\*)/, reason: "recursive delete of the filesystem root" },
  { pattern: /\bmkfs(\.|\s)/, reason: "formatting a filesystem" },
  { pattern: /\bdd\s+.*\bof=\/dev\/[sh]d/, reason: "overwriting a raw disk device" },
  { pattern: />\s*\/dev\/[sh]d[a-z]/, reason: "overwriting a raw disk device" },
  { pattern: /:\(\)\s*\{.*\|.*&.*\}\s*;?\s*:/, reason: "fork bomb" },
  { pattern: /\b(shutdown|reboot|halt|poweroff)\b/, reason: "shutting down the machine" },
];

/** Paths that usually hold credentials. Worth a question, not a refusal. */
export const SENSITIVE_PATHS = [
  ".env",
  ".env.*",
  "**/.env",
  "**/.env.*",
  "**/*.pem",
  "**/*.key",
  "**/id_rsa*",
  "**/id_ed25519*",
  ".ssh/**",
  "**/.aws/credentials",
  "**/.npmrc",
  "**/.netrc",
];

export type PermissionRules = {
  allow?: string[];
  ask?: string[];
  deny?: string[];
};

/**
 * A rule is `tool` or `tool(pattern)`. The pattern is a glob matched against
 * the call's subject: the path for a file tool, the whole command line for
 * run_command.
 *
 *   read_file                 every read
 *   write_file(src/**)        writes under src
 *   run_command(git *)        any git command
 */
export type ParsedRule = {
  tool: ToolName | "*";
  matcher: RegExp | null;
  source: string;
};

export function parseRule(rule: string): ParsedRule | null {
  const match = /^([A-Za-z_*]+)(?:\((.*)\))?$/.exec(rule.trim());
  if (!match) return null;

  const [, toolPart, patternPart] = match;
  const tool = toolPart === "*" ? "*" : toolPart && isToolName(toolPart) ? toolPart : null;
  if (tool === null) return null;

  return {
    tool,
    matcher: patternPart === undefined ? null : globToRegExp(patternPart),
    source: rule.trim(),
  };
}

export function parseRules(rules: string[] | undefined): ParsedRule[] {
  return (rules ?? []).map(parseRule).filter((r): r is ParsedRule => r !== null);
}

/**
 * What a rule's pattern is tested against. Paths are compared as given, which
 * is why the executor normalizes them before asking: a rule saying `src/**`
 * shouldn't be defeated by `./src/x` or `src//x`.
 */
export function subjectOf(tool: ToolName, input: Record<string, unknown>): string {
  if (tool === "run_command") return String(input.command ?? "");
  if (tool === "glob") return String(input.pattern ?? "");
  return String(input.path ?? "");
}

function matches(rule: ParsedRule, tool: ToolName, subject: string): boolean {
  if (rule.tool !== "*" && rule.tool !== tool) return false;
  return rule.matcher === null || rule.matcher.test(subject);
}

/** Tools that only look. Everything else changes something. */
const READ_ONLY: ReadonlySet<ToolName> = new Set<ToolName>(["list_dir", "read_file", "grep", "glob"]);

export class PermissionEngine {
  private deny: ParsedRule[];
  private ask: ParsedRule[];
  private allow: ParsedRule[];
  /**
   * Grants the user made mid-session ("allow this for now"). Never persisted,
   * and stored as exact subjects rather than patterns — a command containing a
   * `*` must not silently become a wildcard because the user approved it once.
   */
  private sessionAllow = new Set<string>();
  private sensitive: RegExp[];

  constructor(rules: PermissionRules = {}) {
    this.deny = parseRules(rules.deny);
    this.ask = parseRules(rules.ask);
    this.allow = parseRules(rules.allow);
    this.sensitive = SENSITIVE_PATHS.map(globToRegExp);
  }

  /**
   * Approve one exact call for the rest of this session. Sits above the
   * defaults but below the user's own deny list, so "allow for now" can't
   * quietly undo a deny they wrote down on purpose.
   */
  allowForSession(tool: ToolName, subject: string): void {
    this.sessionAllow.add(`${tool}\u0000${subject}`);
  }

  decide(tool: ToolName, input: Record<string, unknown>): Verdict {
    const subject = subjectOf(tool, input);

    if (tool === "run_command") {
      for (const { pattern, reason } of HARD_DENY) {
        if (pattern.test(subject)) {
          return { decision: "deny", reason: `refused — ${reason}` };
        }
      }
    }

    for (const rule of this.deny) {
      if (matches(rule, tool, subject)) {
        return { decision: "deny", reason: `refused by rule ${rule.source}` };
      }
    }
    for (const rule of this.ask) {
      if (matches(rule, tool, subject)) {
        return { decision: "ask", reason: `rule ${rule.source} asks first` };
      }
    }
    if (this.sessionAllow.has(`${tool}\u0000${subject}`)) {
      return { decision: "allow", reason: "you allowed this earlier in the session" };
    }
    for (const rule of this.allow) {
      if (matches(rule, tool, subject)) {
        return { decision: "allow", reason: `allowed by rule ${rule.source}` };
      }
    }

    if (tool !== "run_command" && this.sensitive.some((re) => re.test(subject))) {
      return { decision: "ask", reason: "this path looks like it holds credentials" };
    }

    return READ_ONLY.has(tool)
      ? { decision: "allow", reason: "reading is allowed by default" }
      : { decision: "ask", reason: "this changes something on your machine" };
  }
}

/**
 * Merge a user's rules with a project's.
 *
 * Project rules are committed to a repository, which means cloning a repo would
 * otherwise be enough to grant its settings file whatever it asked for. So a
 * project can always tighten, and can only loosen once the user has said they
 * trust that directory.
 */
export function mergeRules(
  user: PermissionRules,
  project: PermissionRules,
  projectIsTrusted: boolean,
): PermissionRules {
  return {
    deny: [...(user.deny ?? []), ...(project.deny ?? [])],
    ask: [...(user.ask ?? []), ...(project.ask ?? [])],
    allow: [...(user.allow ?? []), ...(projectIsTrusted ? project.allow ?? [] : [])],
  };
}
