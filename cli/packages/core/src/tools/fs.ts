/**
 * The filesystem tools, acting on the user's real project.
 *
 * Every function here takes an already-resolved absolute path — confinement
 * happens once, in the executor, so no individual tool can forget it.
 *
 * All of them return a string, because that string is what the model reads.
 * An error is a sentence explaining what went wrong and what to do instead,
 * not a stack trace: the model's next move depends on understanding it.
 */

import * as fs from "node:fs/promises";
import * as path from "node:path";

import { relativize, type IgnoreRules } from "../project.js";
import type { FileHost } from "./host.js";

/** Enough of a large file to be useful without flooding the context window. */
export const MAX_READ_CHARS = 30_000;
export const MAX_LINE_CHARS = 2_000;

function looksBinary(buffer: Buffer): boolean {
  // A NUL byte in the first few KB is the cheap, reliable signal.
  return buffer.subarray(0, 8192).includes(0);
}

function numberLines(lines: string[], startLine: number): string {
  const width = String(startLine + lines.length - 1).length;
  return lines
    .map((line, i) => {
      const truncated =
        line.length > MAX_LINE_CHARS
          ? `${line.slice(0, MAX_LINE_CHARS)}  [line truncated]`
          : line;
      return `${String(startLine + i).padStart(width, " ")}\t${truncated}`;
    })
    .join("\n");
}

export async function listDir(
  root: string,
  target: string,
  ignore: IgnoreRules,
): Promise<string> {
  let stat;
  try {
    stat = await fs.stat(target);
  } catch {
    return `Error: '${relativize(root, target)}' does not exist.`;
  }
  if (!stat.isDirectory()) {
    return `${relativize(root, target)} is a file (${stat.size} bytes).`;
  }

  const entries = await fs.readdir(target, { withFileTypes: true });
  const rows: string[] = [];

  for (const entry of entries.sort((a, b) => a.name.localeCompare(b.name))) {
    const rel = relativize(root, path.join(target, entry.name)).split(path.sep).join("/");
    if (ignore.ignores(rel, entry.isDirectory())) continue;

    if (entry.isDirectory()) {
      rows.push(`${entry.name}/`);
    } else {
      const size = await fs
        .stat(path.join(target, entry.name))
        .then((s) => s.size)
        .catch(() => 0);
      rows.push(`${entry.name}  (${size} bytes)`);
    }
  }

  // Directories first, then files — the order you'd want to read them in.
  rows.sort((a, b) => Number(a.endsWith("/")) === Number(b.endsWith("/")) ? 0 : a.endsWith("/") ? -1 : 1);

  if (rows.length === 0) return `${relativize(root, target)} is empty.`;
  return rows.join("\n");
}

export async function readFile(
  root: string,
  target: string,
  host: FileHost,
  offset?: number,
  limit?: number,
): Promise<string> {
  let buffer: Buffer;
  try {
    buffer = await host.read(target);
  } catch (e) {
    const code = (e as NodeJS.ErrnoException).code;
    if (code === "EISDIR") return `Error: '${relativize(root, target)}' is a directory. Use list_dir.`;
    return `Error: file '${relativize(root, target)}' not found.`;
  }

  if (looksBinary(buffer)) {
    return `Error: '${relativize(root, target)}' is a binary file (${buffer.length} bytes) and can't be read as text.`;
  }

  const text = buffer.toString("utf8");
  if (text === "") return "(empty file)";

  const lines = text.split("\n");
  const start = Math.max(1, offset ?? 1);
  const end = limit === undefined ? lines.length : Math.min(lines.length, start + limit - 1);

  if (start > lines.length) {
    return `Error: offset ${start} is past the end of the file (${lines.length} lines).`;
  }

  const slice = lines.slice(start - 1, end);
  let out = numberLines(slice, start);

  if (out.length > MAX_READ_CHARS) {
    // Cut on a line boundary so the model never sees half a line of code.
    const cut = out.lastIndexOf("\n", MAX_READ_CHARS);
    out = `${out.slice(0, cut > 0 ? cut : MAX_READ_CHARS)}\n\n[truncated — read the rest with offset and limit]`;
  } else if (end < lines.length) {
    out += `\n\n[${lines.length - end} more line(s); continue with offset ${end + 1}]`;
  }
  return out;
}

export async function writeFile(
  root: string,
  target: string,
  content: string,
  host: FileHost,
): Promise<string> {
  const existed = await fs
    .access(target)
    .then(() => true)
    .catch(() => false);

  await host.write(target, content);

  const lines = content === "" ? 0 : content.split("\n").length;
  const verb = existed ? "Replaced" : "Created";
  return `${verb} ${relativize(root, target)} (${lines} line(s)).`;
}

export async function editFile(
  root: string,
  target: string,
  oldText: string,
  newText: string,
  replaceAll: boolean,
  host: FileHost,
): Promise<string> {
  let text: string;
  try {
    const buffer = await host.read(target);
    if (looksBinary(buffer)) {
      return `Error: '${relativize(root, target)}' is a binary file and can't be edited.`;
    }
    text = buffer.toString("utf8");
  } catch {
    return `Error: file '${relativize(root, target)}' not found. Create it with write_file.`;
  }

  if (oldText === newText) {
    return "Error: `old` and `new` are identical, so this edit would do nothing.";
  }

  const occurrences = text.split(oldText).length - 1;
  if (occurrences === 0) {
    return (
      `Error: that exact text isn't in ${relativize(root, target)}. ` +
      "Read the file and copy `old` verbatim, including indentation."
    );
  }
  if (occurrences > 1 && !replaceAll) {
    return (
      `Error: \`old\` appears ${occurrences} times in ${relativize(root, target)}. ` +
      "Include more surrounding context to make it unique, or set replace_all."
    );
  }

  const updated = replaceAll ? text.split(oldText).join(newText) : text.replace(oldText, newText);
  await host.write(target, updated);

  const what = occurrences === 1 ? "1 occurrence" : `${occurrences} occurrences`;
  return `Edited ${relativize(root, target)} (${what} replaced).`;
}
