/**
 * Confinement, ignore rules, and project discovery.
 *
 * resolveInProject is the security boundary for the whole client: the paths it
 * checks were chosen by a model, which means a model that has read a hostile
 * file. Most of what follows is that function being told to leave the project.
 */

import assert from "node:assert/strict";
import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";
import { after, before, describe, test } from "node:test";

import {
  CONTEXT_FILENAME,
  IgnoreRules,
  PathEscapeError,
  findProjectRoot,
  globToRegExp,
  loadProjectContext,
  resolveInProject,
} from "../dist/index.js";

let sandbox: string;
let project: string;

before(async () => {
  sandbox = await fs.mkdtemp(path.join(os.tmpdir(), "ember-project-"));
  project = path.join(sandbox, "project");
  await fs.mkdir(path.join(project, "src", "deep"), { recursive: true });
  await fs.mkdir(path.join(sandbox, "outside"), { recursive: true });
  await fs.writeFile(path.join(project, "src", "app.ts"), "export const a = 1;\n");
  await fs.writeFile(path.join(sandbox, "outside", "secret.txt"), "not yours\n");
});

after(async () => {
  await fs.rm(sandbox, { recursive: true, force: true });
});

describe("glob translation", () => {
  test("* stops at a directory separator", () => {
    const re = globToRegExp("src/*.ts");
    assert.equal(re.test("src/app.ts"), true);
    assert.equal(re.test("src/deep/app.ts"), false);
  });

  test("** crosses directories, and matches zero of them", () => {
    const re = globToRegExp("src/**/*.ts");
    assert.equal(re.test("src/app.ts"), true, "**/ should match zero directories");
    assert.equal(re.test("src/deep/app.ts"), true);
    assert.equal(re.test("other/app.ts"), false);
  });

  test("? matches one character, not a separator", () => {
    const re = globToRegExp("a?.ts");
    assert.equal(re.test("ab.ts"), true);
    assert.equal(re.test("a/b.ts"), false);
  });

  test("regex metacharacters in a pattern are literal", () => {
    // Otherwise a rule for `run_command(npm run build)` would be a regex, and
    // a pattern like `a.b` would match `axb`.
    const re = globToRegExp("a.b+c");
    assert.equal(re.test("a.b+c"), true);
    assert.equal(re.test("axbbc"), false);
  });
});

describe("path confinement", () => {
  test("a path inside the project resolves", async () => {
    const resolved = await resolveInProject(project, "src/app.ts");
    assert.equal(resolved, path.join(await fs.realpath(project), "src", "app.ts"));
  });

  test("a file that doesn't exist yet still resolves", async () => {
    const resolved = await resolveInProject(project, "src/new/file.ts");
    assert.ok(resolved.endsWith(path.join("src", "new", "file.ts")));
  });

  test("..  is refused", async () => {
    await assert.rejects(
      () => resolveInProject(project, "../outside/secret.txt"),
      PathEscapeError,
    );
  });

  test("a deeply disguised ..  is refused", async () => {
    await assert.rejects(
      () => resolveInProject(project, "src/deep/../../../outside/secret.txt"),
      PathEscapeError,
    );
  });

  test("an absolute path outside the project is refused", async () => {
    await assert.rejects(() => resolveInProject(project, "/etc/passwd"), PathEscapeError);
  });

  test("a symlink pointing out of the project is refused", async () => {
    // The one that plain path.resolve would wave through: every segment looks
    // local, and only the filesystem knows where it really goes.
    const link = path.join(project, "escape");
    await fs.symlink(path.join(sandbox, "outside"), link);
    await assert.rejects(() => resolveInProject(project, "escape/secret.txt"), PathEscapeError);
    await fs.rm(link);
  });

  test("writing through a symlinked directory is refused", async () => {
    const link = path.join(project, "src", "out");
    await fs.symlink(path.join(sandbox, "outside"), link);
    await assert.rejects(() => resolveInProject(project, "src/out/new.txt"), PathEscapeError);
    await fs.rm(link);
  });

  test("the project root itself resolves", async () => {
    const resolved = await resolveInProject(project, ".");
    assert.equal(resolved, await fs.realpath(project));
  });

  test("a sibling directory sharing a name prefix is refused", async () => {
    // project-evil starts with the same string as project; a naive
    // startsWith check without the separator would let it through.
    const sibling = path.join(sandbox, "project-evil");
    await fs.mkdir(sibling, { recursive: true });
    await assert.rejects(
      () => resolveInProject(project, "../project-evil/x.txt"),
      PathEscapeError,
    );
  });
});

describe("ignore rules", () => {
  test("build output and vcs directories are always ignored", () => {
    const rules = new IgnoreRules();
    assert.equal(rules.ignores("node_modules", true), true);
    assert.equal(rules.ignores(".git", true), true);
    assert.equal(rules.ignores("src/__pycache__", true), true);
  });

  test("a bare pattern matches at any depth", () => {
    const rules = new IgnoreRules();
    rules.add("*.log\n");
    assert.equal(rules.ignores("app.log", false), true);
    assert.equal(rules.ignores("src/deep/app.log", false), true);
    assert.equal(rules.ignores("app.txt", false), false);
  });

  test("a pattern with a slash is anchored to the root", () => {
    const rules = new IgnoreRules();
    rules.add("build/output\n");
    assert.equal(rules.ignores("build/output", true), true);
    assert.equal(rules.ignores("src/build/output", true), false);
  });

  test("a trailing slash means directories only", () => {
    const rules = new IgnoreRules();
    rules.add("cache/\n");
    assert.equal(rules.ignores("cache", true), true);
    assert.equal(rules.ignores("cache", false), false);
  });

  test("a later negation rescues a path", () => {
    const rules = new IgnoreRules();
    rules.add("*.log\n!keep.log\n");
    assert.equal(rules.ignores("app.log", false), true);
    assert.equal(rules.ignores("keep.log", false), false);
  });

  test("contents of an ignored directory are ignored too", () => {
    const rules = new IgnoreRules();
    rules.add("dist/\n");
    assert.equal(rules.ignores("dist/bundle.js", false), true);
  });

  test("comments and blank lines are skipped", () => {
    const rules = new IgnoreRules();
    rules.add("# a comment\n\n*.tmp\n");
    assert.equal(rules.ignores("# a comment", false), false);
    assert.equal(rules.ignores("x.tmp", false), true);
  });
});

describe("finding the project", () => {
  test("a directory with a marker is its own root", async () => {
    await fs.writeFile(path.join(project, "package.json"), "{}\n");
    assert.equal(await findProjectRoot(project), project);
  });

  test("a subdirectory finds the root above it", async () => {
    assert.equal(await findProjectRoot(path.join(project, "src", "deep")), project);
  });

  test("a directory with no marker anywhere is its own root", async () => {
    // Never silently scope the agent to a whole home directory because someone
    // ran it in an empty folder.
    const bare = path.join(sandbox, "bare");
    await fs.mkdir(bare, { recursive: true });
    assert.equal(await findProjectRoot(bare), bare);
  });
});

describe("project context", () => {
  test("absent EMBER.md is not an error", async () => {
    assert.equal(await loadProjectContext(path.join(sandbox, "bare")), "");
  });

  test("the project's instructions are loaded", async () => {
    await fs.writeFile(path.join(project, CONTEXT_FILENAME), "Use tabs.\n");
    assert.equal(await loadProjectContext(project), "Use tabs.");
  });
});
