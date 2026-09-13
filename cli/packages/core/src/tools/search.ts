/**
 * Finding things: grep by content, glob by path.
 *
 * Both walk the project themselves rather than shelling out to ripgrep or find,
 * so behaviour is identical on every machine and doesn't depend on what the
 * user happens to have installed. Both respect the ignore rules — a search that
 * returns node_modules is worse than useless, it buries the answer.
 */

import * as fs from "node:fs/promises";
import * as path from "node:path";

import { globToRegExp, relativize, type IgnoreRules } from "../project.js";

/** A walk has to end even in a pathological tree. */
const MAX_FILES_SCANNED = 20_000;
const MAX_FILE_BYTES = 2_000_000;

async function* walk(
  root: string,
  dir: string,
  ignore: IgnoreRules,
  budget: { scanned: number },
): AsyncGenerator<string> {
  let entries;
  try {
    entries = await fs.readdir(dir, { withFileTypes: true });
  } catch {
    return; // Unreadable directory: skip it rather than fail the whole search.
  }

  for (const entry of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    if (budget.scanned >= MAX_FILES_SCANNED) return;

    const absolute = path.join(dir, entry.name);
    const rel = relativize(root, absolute).split(path.sep).join("/");
    if (ignore.ignores(rel, entry.isDirectory())) continue;

    if (entry.isDirectory()) {
      yield* walk(root, absolute, ignore, budget);
    } else if (entry.isFile()) {
      budget.scanned++;
      yield absolute;
    }
  }
}

export type GrepOptions = {
  pattern: string;
  caseInsensitive: boolean;
  glob?: string | undefined;
  maxResults: number;
};

export async function grep(
  root: string,
  target: string,
  ignore: IgnoreRules,
  options: GrepOptions,
): Promise<string> {
  let regex: RegExp;
  try {
    regex = new RegExp(options.pattern, options.caseInsensitive ? "i" : "");
  } catch (e) {
    return `Error: '${options.pattern}' isn't a valid regular expression (${(e as Error).message}).`;
  }

  const fileFilter = options.glob ? globToRegExp(options.glob) : null;
  const stat = await fs.stat(target).catch(() => null);
  if (stat === null) return `Error: '${relativize(root, target)}' does not exist.`;

  const files = stat.isFile()
    ? (async function* () {
        yield target;
      })()
    : walk(root, target, ignore, { scanned: 0 });

  const hits: string[] = [];
  let filesWithHits = 0;
  let truncated = false;

  for await (const file of files) {
    const rel = relativize(root, file).split(path.sep).join("/");
    if (fileFilter && !fileFilter.test(rel)) continue;

    const size = await fs.stat(file).then((s) => s.size).catch(() => Infinity);
    if (size > MAX_FILE_BYTES) continue;

    let text: string;
    try {
      const buffer = await fs.readFile(file);
      if (buffer.subarray(0, 8192).includes(0)) continue; // binary
      text = buffer.toString("utf8");
    } catch {
      continue;
    }

    let hitInThisFile = false;
    const lines = text.split("\n");
    for (let i = 0; i < lines.length; i++) {
      const line = lines[i]!;
      if (!regex.test(line)) continue;

      if (hits.length >= options.maxResults) {
        truncated = true;
        break;
      }
      hitInThisFile = true;
      hits.push(`${rel}:${i + 1}: ${line.length > 400 ? `${line.slice(0, 400)}…` : line.trim()}`);
    }
    if (hitInThisFile) filesWithHits++;
    if (truncated) break;
  }

  if (hits.length === 0) {
    return `No matches for /${options.pattern}/ in ${relativize(root, target)}.`;
  }

  const header = `${hits.length} match(es) in ${filesWithHits} file(s):`;
  const footer = truncated ? `\n\n[stopped at ${options.maxResults} results — narrow the pattern]` : "";
  return `${header}\n${hits.join("\n")}${footer}`;
}

export async function glob(
  root: string,
  target: string,
  ignore: IgnoreRules,
  pattern: string,
  limit = 300,
): Promise<string> {
  const regex = globToRegExp(pattern);
  const base = relativize(root, target).split(path.sep).join("/");

  const matches: { rel: string; mtime: number }[] = [];
  for await (const file of walk(root, target, ignore, { scanned: 0 })) {
    const rel = relativize(root, file).split(path.sep).join("/");
    // A pattern is written relative to where the search started, so match
    // against that rather than against the project root.
    const subject = base === "." ? rel : rel.slice(base.length + 1);
    if (!regex.test(subject)) continue;

    const mtime = await fs.stat(file).then((s) => s.mtimeMs).catch(() => 0);
    matches.push({ rel, mtime });
    if (matches.length >= limit) break;
  }

  if (matches.length === 0) return `No files match '${pattern}'.`;

  // Most recently modified first: when a pattern matches a lot, the file
  // someone just touched is usually the one being asked about.
  matches.sort((a, b) => b.mtime - a.mtime);
  const capped = matches.length >= limit ? `\n\n[stopped at ${limit} files]` : "";
  return matches.map((m) => m.rel).join("\n") + capped;
}
