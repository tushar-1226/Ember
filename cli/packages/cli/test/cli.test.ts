/**
 * The parts of the CLI that are logic rather than pixels: argument parsing,
 * diffs, the Markdown parser, and the one-line tool summaries.
 *
 * The rendering itself isn't tested here — asserting on Ink output would mostly
 * assert on Ink. What's tested is everything the rendering is a function of.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { parseArgs } from "../dist/args.js";
import { diffLines } from "../dist/diff.js";
import { parseBlocks, parseSpans } from "../dist/ui/Markdown.js";
import { describeTool, summarizeResult } from "../dist/ui/Transcript.js";

describe("arguments", () => {
  test("no arguments starts a session", () => {
    assert.deepEqual(parseArgs([]), { command: "interactive" });
  });

  test("a bare prompt starts a session and asks", () => {
    assert.deepEqual(parseArgs(["fix", "the", "test"]), {
      command: "interactive",
      prompt: "fix the test",
    });
  });

  test("-p prints one reply", () => {
    const parsed = parseArgs(["-p", "summarize src/"]);
    assert.equal(parsed.command, "print");
    assert.equal(parsed.command === "print" && parsed.prompt, "summarize src/");
  });

  test("-p with the prompt as positionals also works", () => {
    // `ember -p fix the build` is what people type, flag first, quotes second.
    const parsed = parseArgs(["-p", "--", "fix", "the", "build"]);
    assert.equal(parsed.command === "print" && parsed.prompt, "fix the build");
  });

  test("-p with nothing to say is an error, not an empty turn", () => {
    assert.equal(parseArgs(["-p"]).command, "error");
  });

  test("subcommands win over prompts", () => {
    assert.deepEqual(parseArgs(["login"]), { command: "login" });
    assert.deepEqual(parseArgs(["logout"]), { command: "logout" });
  });

  test("options are read in either form", () => {
    assert.equal(parseArgs(["--model", "chat"]).command === "interactive" &&
      (parseArgs(["--model", "chat"]) as { model?: string }).model, "chat");
    assert.equal((parseArgs(["--model=chat"]) as { model?: string }).model, "chat");
    assert.equal((parseArgs(["-m", "lite", "hello"]) as { model?: string }).model, "lite");
  });

  test("--resume carries a thread", () => {
    assert.equal((parseArgs(["-r", "cli-memo-2026-09-13-ab12"]) as { threadId?: string }).threadId,
      "cli-memo-2026-09-13-ab12");
  });

  test("everything after -- is prompt text, flags included", () => {
    const parsed = parseArgs(["--", "--model", "is", "a", "flag"]);
    assert.equal(parsed.command === "interactive" && parsed.prompt, "--model is a flag");
  });

  test("approval and quiet switches are read", () => {
    const parsed = parseArgs(["-p", "go", "-y", "-q"]);
    assert.equal(parsed.command === "print" && parsed.yes, true);
    assert.equal(parsed.command === "print" && parsed.quiet, true);
  });

  test("threads is a subcommand, not a prompt", () => {
    assert.deepEqual(parseArgs(["threads"]), { command: "threads" });
  });

  test("--as-of takes a calendar day", () => {
    assert.equal((parseArgs(["--as-of", "2026-01-15"]) as { asOf?: string }).asOf, "2026-01-15");
    assert.equal((parseArgs(["-p", "x", "--as-of=2026-01-15"]) as { asOf?: string }).asOf, "2026-01-15");
  });

  test("a date that isn't one is refused rather than sent", () => {
    // The backend would reject it too, but not before a turn has been spent.
    for (const bad of ["last tuesday", "2026-13-01", "2026-02-30", "15/01/2026", "2026-01-15T10:00"]) {
      assert.equal(parseArgs(["--as-of", bad]).command, "error", bad);
    }
  });

  test("help and version short-circuit everything", () => {
    assert.deepEqual(parseArgs(["login", "--help"]), { command: "help" });
    assert.deepEqual(parseArgs(["-p", "x", "-v"]), { command: "version" });
  });
});

describe("diffs", () => {
  test("a one-line change shows just that line, with context", () => {
    const before = "a\nb\nc\nd\ne\n";
    const after = "a\nb\nX\nd\ne\n";
    const diff = diffLines(before, after);

    assert.equal(diff.added, 1);
    assert.equal(diff.removed, 1);
    assert.deepEqual(
      diff.lines.filter((l) => l.kind !== "context").map((l) => `${l.kind}:${l.text}`),
      ["removed:c", "added:X"],
    );
  });

  test("changed lines carry the right numbers", () => {
    const diff = diffLines("a\nb\nc\n", "a\nB\nc\n");
    const removed = diff.lines.find((l) => l.kind === "removed");
    const added = diff.lines.find((l) => l.kind === "added");
    assert.equal(removed?.oldNumber, 2);
    assert.equal(added?.newNumber, 2);
  });

  test("a new file is all additions", () => {
    const diff = diffLines("", "one\ntwo\n");
    assert.equal(diff.removed, 0);
    assert.equal(diff.added, 2);
  });

  test("an insertion isn't reported as a rewrite", () => {
    // The naive version — treat the whole differing middle as replaced — would
    // claim three removals here, and the user would think they were losing code.
    const diff = diffLines("a\nb\nc\n", "a\nnew\nb\nc\n");
    assert.equal(diff.removed, 0);
    assert.equal(diff.added, 1);
  });

  test("identical input produces no changes", () => {
    const diff = diffLines("same\n", "same\n");
    assert.equal(diff.added, 0);
    assert.equal(diff.removed, 0);
  });

  test("a huge change is capped rather than flooding the prompt", () => {
    const before = Array.from({ length: 500 }, (_, i) => `line ${i}`).join("\n");
    const after = Array.from({ length: 500 }, (_, i) => `changed ${i}`).join("\n");
    const diff = diffLines(before, after, 3, 40);
    assert.ok(diff.lines.length <= 40);
    assert.ok(diff.elided > 0);
  });

  test("a trailing newline isn't a phantom line", () => {
    const diff = diffLines("a\n", "a\nb\n");
    assert.equal(diff.added, 1);
    assert.equal(diff.removed, 0);
  });
});

describe("markdown", () => {
  test("a fenced block keeps its language and body", () => {
    const blocks = parseBlocks("before\n```ts\nconst a = 1;\n```\nafter");
    const code = blocks.find((b) => b.kind === "code");
    assert.equal(code?.kind === "code" && code.language, "ts");
    assert.deepEqual(code?.kind === "code" && code.lines, ["const a = 1;"]);
  });

  test("an unterminated fence is normal while streaming", () => {
    // Half a code block arrives on nearly every turn. It must render, not throw.
    const blocks = parseBlocks("```py\nprint(1)");
    const code = blocks.find((b) => b.kind === "code");
    assert.equal(code?.kind === "code" && code.open, true);
    assert.deepEqual(code?.kind === "code" && code.lines, ["print(1)"]);
  });

  test("headings, lists and quotes are recognized", () => {
    const kinds = parseBlocks("# Title\n- one\n- two\n> note").map((b) => b.kind);
    assert.deepEqual(kinds, ["heading", "list", "list", "quote"]);
  });

  test("a fence inside a list isn't mistaken for prose", () => {
    const blocks = parseBlocks("- item\n\n```\nx\n```");
    assert.deepEqual(blocks.map((b) => b.kind), ["list", "code"]);
  });

  test("inline code and emphasis are split out", () => {
    const spans = parseSpans("use `npm test` and **stop**");
    assert.deepEqual(
      spans.map((s) => [s.text, s.code ?? s.bold ?? false]),
      [["use ", false], ["npm test", true], [" and ", false], ["stop", true]],
    );
  });

  test("an unclosed marker stays literal", () => {
    const spans = parseSpans("a * b");
    assert.deepEqual(spans, [{ text: "a * b" }]);
  });

  test("plain prose survives untouched", () => {
    assert.deepEqual(parseSpans("nothing special"), [{ text: "nothing special" }]);
  });
});

describe("one-line summaries", () => {
  test("a tool call is described by what it does, not its name", () => {
    assert.equal(describeTool("read_file", { path: "src/app.ts" }), "read src/app.ts");
    assert.equal(describeTool("grep", { pattern: "TODO", path: "src" }), "grep /TODO/ in src");
    assert.equal(describeTool("run_command", { command: "npm test" }), "npm test");
    assert.equal(describeTool("list_dir", {}), "list .");
  });

  test("a successful command reads as success", () => {
    assert.deepEqual(summarizeResult("exit 0\nall good"), { detail: "ok, 1 lines", status: "ok" });
  });

  test("a failing command is marked, not buried", () => {
    assert.deepEqual(summarizeResult("exit 1\nboom"), { detail: "exit 1", status: "error" });
  });

  test("a tool error keeps its explanation", () => {
    const summary = summarizeResult("Error: file 'x.ts' not found.");
    assert.equal(summary.status, "error");
    assert.match(summary.detail, /not found/);
  });

  test("long output collapses to a count", () => {
    const summary = summarizeResult("a\nb\nc\nd");
    assert.deepEqual(summary, { detail: "4 lines", status: "ok" });
  });
});
