/**
 * The executor: validation, confinement, approval, and the tools themselves.
 *
 * Every test here runs against a real temporary project, because the things
 * worth checking — a symlink that escapes, an edit that matches twice, a
 * command that times out — are all things a mock would let through.
 */

import assert from "node:assert/strict";
import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";
import { afterEach, before, after, beforeEach, describe, test } from "node:test";

import {
  IgnoreRules,
  PermissionEngine,
  ToolExecutor,
  type ApprovalRequest,
  type ApprovalResponse,
} from "../dist/index.js";

let sandbox: string;
let root: string;
let asked: ApprovalRequest[] = [];
let answer: ApprovalResponse = "once";

function build(rules = {}): ToolExecutor {
  const ignore = new IgnoreRules();
  ignore.add("ignored/\n*.log\n");
  return new ToolExecutor({
    root,
    permissions: new PermissionEngine(rules),
    approve: async (request) => {
      asked.push(request);
      return answer;
    },
    ignore,
  });
}

const text = (outcome: { output: string } | { error: string }) =>
  "output" in outcome ? outcome.output : `ERROR: ${outcome.error}`;

before(async () => {
  sandbox = await fs.mkdtemp(path.join(os.tmpdir(), "ember-exec-"));
  root = path.join(sandbox, "project");
  await fs.mkdir(path.join(sandbox, "outside"), { recursive: true });
  await fs.writeFile(path.join(sandbox, "outside", "secret.txt"), "not yours\n");
});

after(async () => {
  await fs.rm(sandbox, { recursive: true, force: true });
});

beforeEach(async () => {
  await fs.rm(root, { recursive: true, force: true });
  await fs.mkdir(path.join(root, "src", "deep"), { recursive: true });
  await fs.mkdir(path.join(root, "ignored"), { recursive: true });
  await fs.writeFile(path.join(root, "src", "app.ts"), "const a = 1;\nconst b = 2;\nexport { a, b };\n");
  await fs.writeFile(path.join(root, "src", "deep", "util.ts"), "export const util = () => 0;\n");
  await fs.writeFile(path.join(root, "README.md"), "# Project\n");
  await fs.writeFile(path.join(root, "ignored", "junk.ts"), "const junk = 1;\n");
  await fs.writeFile(path.join(root, "debug.log"), "const a = 1;\n");
  asked = [];
  answer = "once";
});

afterEach(() => {
  asked = [];
});

describe("reading", () => {
  test("a file comes back with line numbers", async () => {
    const out = text(await build().execute("read_file", { path: "src/app.ts" }));
    assert.match(out, /^1\tconst a = 1;/m);
    assert.match(out, /^3\texport \{ a, b \};/m);
  });

  test("offset and limit read a window, and say what's left", async () => {
    const out = text(await build().execute("read_file", { path: "src/app.ts", offset: 2, limit: 1 }));
    assert.match(out, /^2\tconst b = 2;/m);
    assert.doesNotMatch(out, /const a = 1/);
    assert.match(out, /more line\(s\); continue with offset 3/);
  });

  test("a missing file explains itself rather than throwing", async () => {
    const out = text(await build().execute("read_file", { path: "nope.ts" }));
    assert.match(out, /^Error: file 'nope.ts' not found/);
  });

  test("a binary file is refused with its size", async () => {
    await fs.writeFile(path.join(root, "blob.bin"), Buffer.from([0x00, 0x01, 0x02]));
    const out = text(await build().execute("read_file", { path: "blob.bin" }));
    assert.match(out, /binary file \(3 bytes\)/);
  });

  test("a directory points at the right tool", async () => {
    const out = text(await build().execute("read_file", { path: "src" }));
    assert.match(out, /is a directory\. Use list_dir/);
  });

  test("listing hides ignored entries", async () => {
    const out = text(await build().execute("list_dir", { path: "." }));
    assert.match(out, /src\//);
    assert.doesNotMatch(out, /ignored/);
    assert.doesNotMatch(out, /debug\.log/);
  });
});

describe("searching", () => {
  test("grep reports file and line", async () => {
    const out = text(await build().execute("grep", { pattern: "const a" }));
    assert.match(out, /src\/app\.ts:1: const a = 1;/);
  });

  test("grep skips ignored files", async () => {
    // debug.log contains the same text; if it shows up, the search is useless
    // in any real repository.
    const out = text(await build().execute("grep", { pattern: "const a" }));
    assert.doesNotMatch(out, /debug\.log/);
    assert.doesNotMatch(out, /ignored\//);
  });

  test("grep can be narrowed by file pattern", async () => {
    const out = text(await build().execute("grep", { pattern: "export", glob: "src/deep/*.ts" }));
    assert.match(out, /util\.ts/);
    assert.doesNotMatch(out, /app\.ts/);
  });

  test("an invalid regex is reported, not thrown", async () => {
    const out = text(await build().execute("grep", { pattern: "([" }));
    assert.match(out, /isn't a valid regular expression/);
  });

  test("no matches says so plainly", async () => {
    const out = text(await build().execute("grep", { pattern: "zzzznotfound" }));
    assert.match(out, /^No matches/);
  });

  test("glob finds files across directories", async () => {
    const out = text(await build().execute("glob", { pattern: "**/*.ts" }));
    assert.match(out, /src\/app\.ts/);
    assert.match(out, /src\/deep\/util\.ts/);
    assert.doesNotMatch(out, /ignored\/junk\.ts/);
  });
});

describe("writing", () => {
  test("a new file is created, with parent directories", async () => {
    const out = text(await build().execute("write_file", { path: "a/b/c.ts", content: "x\n" }));
    assert.match(out, /^Created a\/b\/c\.ts/);
    assert.equal(await fs.readFile(path.join(root, "a/b/c.ts"), "utf8"), "x\n");
  });

  test("replacing an existing file says so", async () => {
    const out = text(await build().execute("write_file", { path: "README.md", content: "# New\n" }));
    assert.match(out, /^Replaced README\.md/);
  });

  test("an edit that matches once applies", async () => {
    const out = text(
      await build().execute("edit_file", { path: "src/app.ts", old: "const b = 2;", new: "const b = 3;" }),
    );
    assert.match(out, /^Edited src\/app\.ts/);
    assert.match(await fs.readFile(path.join(root, "src/app.ts"), "utf8"), /const b = 3;/);
  });

  test("an ambiguous edit is refused with the count", async () => {
    await fs.writeFile(path.join(root, "dup.ts"), "x = 1;\nx = 1;\n");
    const out = text(await build().execute("edit_file", { path: "dup.ts", old: "x = 1;", new: "y = 1;" }));
    assert.match(out, /appears 2 times/);
    assert.equal(await fs.readFile(path.join(root, "dup.ts"), "utf8"), "x = 1;\nx = 1;\n");
  });

  test("replace_all takes them all", async () => {
    await fs.writeFile(path.join(root, "dup.ts"), "x = 1;\nx = 1;\n");
    const out = text(
      await build().execute("edit_file", { path: "dup.ts", old: "x = 1;", new: "y = 1;", replace_all: true }),
    );
    assert.match(out, /2 occurrences replaced/);
    assert.equal(await fs.readFile(path.join(root, "dup.ts"), "utf8"), "y = 1;\ny = 1;\n");
  });

  test("text that isn't there says how to fix it", async () => {
    const out = text(await build().execute("edit_file", { path: "src/app.ts", old: "nope", new: "x" }));
    assert.match(out, /copy `old` verbatim/);
  });

  test("a no-op edit is refused", async () => {
    const out = text(await build().execute("edit_file", { path: "src/app.ts", old: "a", new: "a" }));
    assert.match(out, /identical/);
  });
});

describe("running commands", () => {
  test("output and exit code both come back", async () => {
    const out = text(await build({ allow: ["run_command"] }).execute("run_command", { command: "echo hello" }));
    assert.match(out, /^exit 0/);
    assert.match(out, /hello/);
  });

  test("a failing command is a result, not an exception", async () => {
    // Most interesting commands fail: a test run, a type check, a build.
    const out = text(await build({ allow: ["run_command"] }).execute("run_command", { command: "exit 3" }));
    assert.match(out, /^exit 3/);
  });

  test("stderr is captured too", async () => {
    const out = text(
      await build({ allow: ["run_command"] }).execute("run_command", { command: "echo oops >&2; exit 1" }),
    );
    assert.match(out, /oops/);
  });

  test("it runs in the project root", async () => {
    const out = text(await build({ allow: ["run_command"] }).execute("run_command", { command: "pwd" }));
    assert.match(out, new RegExp(path.basename(root)));
  });

  test("a command that overruns is killed and says so", async () => {
    const out = text(
      await build({ allow: ["run_command"] }).execute("run_command", { command: "sleep 5", timeout: 1 }),
    );
    assert.match(out, /timed out after 1s/);
  });
});

describe("confinement", () => {
  test("reading outside the project is refused", async () => {
    const out = text(await build().execute("read_file", { path: "../outside/secret.txt" }));
    assert.match(out, /outside the project/);
  });

  test("writing outside the project is refused, and writes nothing", async () => {
    const out = text(
      await build({ allow: ["write_file"] }).execute("write_file", {
        path: "../outside/planted.txt",
        content: "x",
      }),
    );
    assert.match(out, /outside the project/);
    await assert.rejects(() => fs.access(path.join(sandbox, "outside", "planted.txt")));
  });

  test("a symlink out of the project is refused", async () => {
    await fs.symlink(path.join(sandbox, "outside"), path.join(root, "escape"));
    const out = text(await build().execute("read_file", { path: "escape/secret.txt" }));
    assert.match(out, /outside the project/);
  });

  test("a tool this client doesn't implement is reported", async () => {
    const out = text(await build().execute("delete_everything", {}));
    assert.match(out, /isn't a tool this client implements/);
  });

  test("missing arguments are reported rather than guessed", async () => {
    assert.match(text(await build().execute("read_file", {})), /needs a `path`/);
    assert.match(text(await build({ allow: ["write_file"] }).execute("write_file", { path: "a" })), /needs `content`/);
    assert.match(text(await build().execute("grep", {})), /needs a `pattern`/);
  });
});

describe("the approval gate", () => {
  test("a read doesn't interrupt anyone", async () => {
    await build().execute("read_file", { path: "src/app.ts" });
    assert.equal(asked.length, 0);
  });

  test("a write asks first, and the file is only written after approval", async () => {
    answer = "once";
    await build().execute("write_file", { path: "new.ts", content: "x\n" });
    assert.equal(asked.length, 1);
    assert.equal(asked[0]?.tool, "write_file");
    assert.equal(await fs.readFile(path.join(root, "new.ts"), "utf8"), "x\n");
  });

  test("declining leaves the disk untouched", async () => {
    answer = "deny";
    const out = text(await build().execute("write_file", { path: "new.ts", content: "x\n" }));
    assert.match(out, /the user declined/);
    await assert.rejects(() => fs.access(path.join(root, "new.ts")));
  });

  test("declining tells the model what to do next", async () => {
    // A bare refusal invites the model to try the same thing again.
    answer = "deny";
    const out = text(await build().execute("run_command", { command: "rm -rf src" }));
    assert.match(out, /Ask what they would prefer instead/);
  });

  test("approving for the session isn't asked again", async () => {
    answer = "session";
    const executor = build();
    await executor.execute("run_command", { command: "npm test" });
    await executor.execute("run_command", { command: "npm test" });
    assert.equal(asked.length, 1);
  });

  test("a hard-denied command never reaches the user", async () => {
    // Prompting for this would train people to approve catastrophes.
    const out = text(await build().execute("run_command", { command: "rm -rf /" }));
    assert.equal(asked.length, 0);
    assert.match(out, /recursive delete of the filesystem root/);
  });

  test("an edit is previewed so the user can see the diff", async () => {
    await build().execute("edit_file", { path: "src/app.ts", old: "const b = 2;", new: "const b = 9;" });
    const preview = asked[0]?.preview;
    assert.ok(preview, "an edit should arrive with before/after");
    assert.match(preview.before, /const b = 2;/);
    assert.match(preview.after, /const b = 9;/);
  });

  test("a path is normalized before rules are matched against it", async () => {
    // Otherwise `deny: write_file(src/**)` is sidestepped by writing ./src/x.
    const executor = build({ deny: ["write_file(src/**)"] });
    const out = text(await executor.execute("write_file", { path: "./src//sneaky.ts", content: "x" }));
    assert.match(out, /refused by rule/);
    await assert.rejects(() => fs.access(path.join(root, "src", "sneaky.ts")));
  });
});

describe("a custom file host", () => {
  test("reads and writes go through it instead of the disk", async () => {
    // This is what lets an editor keep agent edits in its own undo stack, and
    // read the buffer a user is mid-way through typing rather than stale disk.
    const buffers = new Map<string, string>();
    const written: string[] = [];

    const executor = new ToolExecutor({
      root,
      permissions: new PermissionEngine({ allow: ["write_file", "edit_file"] }),
      approve: async () => "once",
      ignore: new IgnoreRules(),
      files: {
        read: async (p) => Buffer.from(buffers.get(p) ?? "unsaved content\n"),
        write: async (p, content) => {
          written.push(p);
          buffers.set(p, content);
        },
      },
    });

    const read = text(await executor.execute("read_file", { path: "src/app.ts" }));
    assert.match(read, /unsaved content/, "should read the host, not the file on disk");

    await executor.execute("write_file", { path: "src/app.ts", content: "from host\n" });
    assert.equal(written.length, 1);
    // The real file is untouched: the host owns persistence.
    assert.match(await fs.readFile(path.join(root, "src/app.ts"), "utf8"), /const a = 1/);

    const edited = text(
      await executor.execute("edit_file", { path: "src/app.ts", old: "from host", new: "edited" }),
    );
    assert.match(edited, /^Edited/);
    assert.equal(buffers.get(path.join(root, "src/app.ts")), "edited\n");
  });

  test("the approval preview shows what the edit will actually act on", async () => {
    // Diffing against the disk while editing a buffer would show the user a
    // change that isn't the one about to happen.
    const seen: string[] = [];
    const executor = new ToolExecutor({
      root,
      permissions: new PermissionEngine(),
      approve: async (request) => {
        seen.push(request.preview?.before ?? "");
        return "deny";
      },
      ignore: new IgnoreRules(),
      files: {
        read: async () => Buffer.from("buffer version\n"),
        write: async () => {},
      },
    });

    await executor.execute("edit_file", { path: "src/app.ts", old: "buffer", new: "changed" });
    assert.deepEqual(seen, ["buffer version\n"]);
  });
});
