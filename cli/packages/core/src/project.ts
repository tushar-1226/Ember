/**
 * Where "the project" is, and what counts as inside it.
 *
 * Every path an Ember tool touches goes through resolveInProject. The server
 * sends paths the model chose, which means they're effectively untrusted input:
 * a model that has been fed a malicious file can be talked into reading
 * ../../.ssh/id_rsa. Confinement is enforced here, once, rather than in each
 * tool.
 */

import { constants } from "node:fs";
import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";

/** Directories never worth walking into, whether or not git ignores them. */
export const ALWAYS_IGNORED = new Set([
  ".git",
  "node_modules",
  "__pycache__",
  ".venv",
  "venv",
  ".next",
  "dist",
  "build",
  ".mypy_cache",
  ".pytest_cache",
  ".ruff_cache",
  ".turbo",
  ".DS_Store",
]);

export class PathEscapeError extends Error {
  constructor(requested: string) {
    super(`path '${requested}' is outside the project`);
    this.name = "PathEscapeError";
  }
}

/**
 * The deepest existing ancestor of a path, resolved through symlinks, with the
 * not-yet-existing tail re-appended.
 *
 * Plain path.resolve is not enough: a symlink inside the project can point
 * anywhere, and writing "through" it would land outside. Nor is realpath alone,
 * because the file being created doesn't exist yet.
 */
async function realResolve(target: string): Promise<string> {
  const tail: string[] = [];
  let current = path.resolve(target);

  for (;;) {
    try {
      const real = await fs.realpath(current);
      return tail.length === 0 ? real : path.join(real, ...tail.reverse());
    } catch {
      const parent = path.dirname(current);
      if (parent === current) {
        // Walked to the filesystem root without finding anything real.
        return tail.length === 0 ? current : path.join(current, ...tail.reverse());
      }
      tail.push(path.basename(current));
      current = parent;
    }
  }
}

/**
 * An absolute path for a model-supplied path, guaranteed to be inside `root`.
 * Throws PathEscapeError otherwise.
 */
export async function resolveInProject(root: string, requested: string): Promise<string> {
  const realRoot = await realResolve(root);
  const resolved = await realResolve(path.resolve(root, requested || "."));

  // The separator matters: without it, a sibling directory whose name merely
  // starts with the root's name would pass.
  if (resolved !== realRoot && !resolved.startsWith(realRoot + path.sep)) {
    throw new PathEscapeError(requested);
  }
  return resolved;
}

/** A path relative to the project root, for display. */
export function relativize(root: string, absolute: string): string {
  const rel = path.relative(root, absolute);
  return rel === "" ? "." : rel;
}

// --- Finding the root -------------------------------------------------------

const ROOT_MARKERS = [".git", "EMBER.md", "package.json", "pyproject.toml", "go.mod", "Cargo.toml"];

/**
 * The project root for a working directory: the nearest ancestor carrying a
 * recognizable marker, or the directory itself.
 *
 * Deliberately never walks past the user's home directory. Running `ember` in a
 * stray directory shouldn't quietly scope the agent to everything they own.
 */
export async function findProjectRoot(startDir: string): Promise<string> {
  const home = os.homedir();
  let current = path.resolve(startDir);

  for (;;) {
    for (const marker of ROOT_MARKERS) {
      try {
        await fs.access(path.join(current, marker), constants.F_OK);
        return current;
      } catch {
        // Not this one.
      }
    }
    const parent = path.dirname(current);
    if (parent === current || current === home) return path.resolve(startDir);
    current = parent;
  }
}

// --- Ignore rules -----------------------------------------------------------

type IgnoreRule = {
  /** Matches the entry the pattern names. */
  self: RegExp;
  /** Matches anything underneath it. */
  inside: RegExp;
  negated: boolean;
  directoryOnly: boolean;
};

/**
 * A subset of .gitignore, honestly scoped: leading `!` negation, a trailing `/`
 * for directory-only, `*`, `**`, and `?`. Not supported: nested .gitignore
 * files, character classes, or `.git/info/exclude`.
 *
 * This governs what gets *walked* by grep and glob. It is not a security
 * boundary and never blocks an explicitly named path — keeping the agent away
 * from secrets is the permission gate's job, not this one's.
 */
export class IgnoreRules {
  private rules: IgnoreRule[] = [];

  static async load(root: string): Promise<IgnoreRules> {
    const rules = new IgnoreRules();
    try {
      rules.add(await fs.readFile(path.join(root, ".gitignore"), "utf8"));
    } catch {
      // No .gitignore is perfectly normal.
    }
    return rules;
  }

  add(contents: string): void {
    for (const raw of contents.split("\n")) {
      const line = raw.trim();
      if (line === "" || line.startsWith("#")) continue;

      const negated = line.startsWith("!");
      let pattern = negated ? line.slice(1) : line;

      const directoryOnly = pattern.endsWith("/");
      if (directoryOnly) pattern = pattern.slice(0, -1);
      if (pattern === "") continue;

      // A pattern with no slash matches at any depth; one with a slash is
      // anchored to the root, which is what git does.
      const anchored = pattern.includes("/");
      if (pattern.startsWith("/")) pattern = pattern.slice(1);

      const body = globToRegExpSource(pattern);
      const head = anchored ? "^" : "(?:^|.*/)";
      this.rules.push({
        self: new RegExp(head + body + "$"),
        inside: new RegExp(head + body + "/.*$"),
        negated,
        directoryOnly,
      });
    }
  }

  /** `relPath` uses forward slashes and is relative to the project root. */
  ignores(relPath: string, isDirectory: boolean): boolean {
    const name = relPath.split("/").pop() ?? relPath;
    if (ALWAYS_IGNORED.has(name)) return true;

    let ignored = false;
    // Last matching rule wins, so a later negation can rescue a path.
    for (const rule of this.rules) {
      // "dist/" names a directory, but it buries everything inside it too — so
      // a file matches such a rule only by being underneath it.
      const hit =
        rule.directoryOnly && !isDirectory
          ? rule.inside.test(relPath)
          : rule.self.test(relPath) || rule.inside.test(relPath);
      if (hit) ignored = !rule.negated;
    }
    return ignored;
  }
}

/**
 * Glob to regular-expression source. `**` crosses directory separators, `*` and
 * `?` do not. Everything else is escaped, so a pattern can't smuggle in regex.
 */
export function globToRegExpSource(pattern: string): string {
  let out = "";
  for (let i = 0; i < pattern.length; i++) {
    const char = pattern[i]!;
    if (char === "*") {
      if (pattern[i + 1] === "*") {
        // `**/` should also match zero directories, so "**/*.ts" finds "a.ts".
        if (pattern[i + 2] === "/") {
          out += "(?:.*/)?";
          i += 2;
        } else {
          out += ".*";
          i += 1;
        }
      } else {
        out += "[^/]*";
      }
    } else if (char === "?") {
      out += "[^/]";
    } else {
      out += char.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
    }
  }
  return out;
}

export function globToRegExp(pattern: string): RegExp {
  return new RegExp("^" + globToRegExpSource(pattern) + "$");
}

// --- Project context --------------------------------------------------------

export const CONTEXT_FILENAME = "EMBER.md";

/**
 * Standing instructions for this project, and for this user everywhere.
 *
 * The project file is committed and shared with the team; the one under
 * ~/.ember is personal. The project's comes last so it wins when they disagree
 * — it's the one that knows what the code actually needs.
 */
export async function loadProjectContext(root: string): Promise<string> {
  const sources = [
    path.join(os.homedir(), ".ember", CONTEXT_FILENAME),
    path.join(root, CONTEXT_FILENAME),
  ];

  const parts: string[] = [];
  for (const source of sources) {
    try {
      const text = (await fs.readFile(source, "utf8")).trim();
      if (text) parts.push(text);
    } catch {
      // Absent is the normal case.
    }
  }
  return parts.join("\n\n");
}
