/**
 * Line diffs for the approval prompt.
 *
 * A prompt that says "write 47 lines to src/app.ts?" isn't a decision anyone can
 * make. Showing what actually changes is the difference between approval and
 * rubber-stamping, which is the whole value of the gate.
 */

export type DiffLine = {
  kind: "context" | "added" | "removed";
  /** Line number in the old file, for context and removals. */
  oldNumber?: number;
  /** Line number in the new file, for context and additions. */
  newNumber?: number;
  text: string;
};

/** Above this, a minimal diff costs more than it's worth; fall back to a block. */
const LCS_LINE_BUDGET = 600;

function splitLines(text: string): string[] {
  if (text === "") return [];
  const lines = text.split("\n");
  // A trailing newline produces a final empty element that isn't a real line.
  if (lines.at(-1) === "") lines.pop();
  return lines;
}

/**
 * Longest common subsequence over lines, as a list of operations. Only ever
 * called on the region that actually differs, after identical head and tail are
 * stripped, so the quadratic table stays small in the common case.
 */
function lcsOps(before: string[], after: string[]): { kind: "keep" | "remove" | "add"; text: string }[] {
  const n = before.length;
  const m = after.length;
  const table: number[][] = Array.from({ length: n + 1 }, () => new Array<number>(m + 1).fill(0));

  for (let i = n - 1; i >= 0; i--) {
    for (let j = m - 1; j >= 0; j--) {
      table[i]![j] =
        before[i] === after[j]
          ? table[i + 1]![j + 1]! + 1
          : Math.max(table[i + 1]![j]!, table[i]![j + 1]!);
    }
  }

  const ops: { kind: "keep" | "remove" | "add"; text: string }[] = [];
  let i = 0;
  let j = 0;
  while (i < n && j < m) {
    if (before[i] === after[j]) {
      ops.push({ kind: "keep", text: before[i]! });
      i++;
      j++;
    } else if (table[i + 1]![j]! >= table[i]![j + 1]!) {
      ops.push({ kind: "remove", text: before[i]! });
      i++;
    } else {
      ops.push({ kind: "add", text: after[j]! });
      j++;
    }
  }
  while (i < n) ops.push({ kind: "remove", text: before[i++]! });
  while (j < m) ops.push({ kind: "add", text: after[j++]! });
  return ops;
}

export type Diff = {
  lines: DiffLine[];
  added: number;
  removed: number;
  /** Lines dropped from the display because the change was very large. */
  elided: number;
};

export function diffLines(before: string, after: string, context = 3, maxLines = 60): Diff {
  const oldLines = splitLines(before);
  const newLines = splitLines(after);

  // Strip the identical head and tail first. For a typical edit_file this
  // leaves a handful of lines, which is what keeps the table below cheap.
  let head = 0;
  while (head < oldLines.length && head < newLines.length && oldLines[head] === newLines[head]) {
    head++;
  }
  let tail = 0;
  while (
    tail < oldLines.length - head &&
    tail < newLines.length - head &&
    oldLines[oldLines.length - 1 - tail] === newLines[newLines.length - 1 - tail]
  ) {
    tail++;
  }

  const oldMiddle = oldLines.slice(head, oldLines.length - tail);
  const newMiddle = newLines.slice(head, newLines.length - tail);

  const ops =
    oldMiddle.length + newMiddle.length > LCS_LINE_BUDGET
      ? [
          ...oldMiddle.map((text) => ({ kind: "remove" as const, text })),
          ...newMiddle.map((text) => ({ kind: "add" as const, text })),
        ]
      : lcsOps(oldMiddle, newMiddle);

  const lines: DiffLine[] = [];
  let oldNumber = head + 1;
  let newNumber = head + 1;

  // Leading context, taken from the stripped head.
  for (let k = Math.max(0, head - context); k < head; k++) {
    lines.push({ kind: "context", oldNumber: k + 1, newNumber: k + 1, text: oldLines[k]! });
  }

  let added = 0;
  let removed = 0;
  for (const op of ops) {
    if (op.kind === "keep") {
      lines.push({ kind: "context", oldNumber, newNumber, text: op.text });
      oldNumber++;
      newNumber++;
    } else if (op.kind === "remove") {
      lines.push({ kind: "removed", oldNumber, text: op.text });
      oldNumber++;
      removed++;
    } else {
      lines.push({ kind: "added", newNumber, text: op.text });
      newNumber++;
      added++;
    }
  }

  // Trailing context.
  const tailStart = oldLines.length - tail;
  for (let k = tailStart; k < Math.min(oldLines.length, tailStart + context); k++) {
    lines.push({
      kind: "context",
      oldNumber: k + 1,
      newNumber: k + 1 - oldLines.length + newLines.length,
      text: oldLines[k]!,
    });
  }

  let elided = 0;
  let shown = lines;
  if (lines.length > maxLines) {
    // Keep the start: a reviewer reads from the top, and the first hunk is
    // usually enough to decide whether the change is what was asked for.
    shown = lines.slice(0, maxLines);
    elided = lines.length - maxLines;
  }

  return { lines: shown, added, removed, elided };
}
