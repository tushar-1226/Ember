/**
 * End to end: the real `ember` binary, a real project on disk, a real socket.
 *
 * Everything between the command line and the filesystem runs for real here —
 * config loading, the handshake, the executor, the permission gate. Only the
 * server is scripted, because the alternative is Postgres and a live model, and
 * neither would make the parts under test any more real.
 */

import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import * as fs from "node:fs/promises";
import * as os from "node:os";
import * as path from "node:path";
import { fileURLToPath } from "node:url";
import { after, before, describe, test } from "node:test";

import { startStubServer, type Peer, type StubServer } from "./ws-server.ts";

const CLI = path.join(path.dirname(fileURLToPath(import.meta.url)), "..", "dist", "index.js");

let sandbox: string;
let project: string;
let home: string;

before(async () => {
  sandbox = await fs.mkdtemp(path.join(os.tmpdir(), "ember-e2e-"));
  project = path.join(sandbox, "project");
  home = path.join(sandbox, "home");

  await fs.mkdir(path.join(project, "src"), { recursive: true });
  await fs.mkdir(home, { recursive: true });
  await fs.writeFile(path.join(project, "package.json"), "{}\n");
  await fs.writeFile(path.join(project, "src", "app.ts"), "const answer = 41;\n");
});

after(async () => {
  await fs.rm(sandbox, { recursive: true, force: true });
});

async function signIn(apiUrl: string): Promise<void> {
  await fs.writeFile(
    path.join(home, "config.json"),
    JSON.stringify({ apiUrl, apiKey: "emb_sk_e2e", userId: "u-e2e" }),
  );
}

type Run = { stdout: string; stderr: string; code: number | null };

function runCli(args: string[], env: Record<string, string> = {}): Promise<Run> {
  return new Promise((resolve) => {
    const child = spawn(process.execPath, [CLI, ...args], {
      cwd: project,
      env: { ...process.env, EMBER_CONFIG_DIR: home, ...env },
    });
    let stdout = "";
    let stderr = "";
    child.stdout.on("data", (d: Buffer) => (stdout += d.toString()));
    child.stderr.on("data", (d: Buffer) => (stderr += d.toString()));
    child.on("close", (code) => resolve({ stdout, stderr, code }));
  });
}

const ready = (peer: Peer) =>
  peer.send({ type: "ready", protocol: 1, user_id: "u-e2e", tools: [] });

describe("a single reply", () => {
  let server: StubServer;

  after(async () => {
    await server?.stop();
  });

  test("connects, authenticates, and prints the reply to stdout", async () => {
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({ type: "text", text: "The answer is 41." });
      peer.send({ type: "done", tokens_in: 5, tokens_out: 4 });
    });
    await signIn(server.url);

    const run = await runCli(["-p", "what is the answer"]);

    assert.equal(run.code, 0);
    assert.equal(run.stdout.trim(), "The answer is 41.");

    const auth = server.received.find((f) => f.type === "auth");
    assert.equal(auth?.token, "emb_sk_e2e", "the stored key should be presented");
    assert.equal(auth?.protocol, 1);

    const message = server.received.find((f) => f.type === "user_message");
    assert.match(String(message?.message), /what is the answer/);
  });
});

describe("the tool round trip", () => {
  let server: StubServer;

  after(async () => {
    await server?.stop();
  });

  test("a read runs against the real file and comes back", async () => {
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({ type: "tool_call", id: "c1", name: "read_file", input: { path: "src/app.ts" } });
      const result = await next("tool_result");
      peer.send({ type: "text", text: `saw: ${String(result.output).trim()}` });
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    const run = await runCli(["-p", "read the file", "-q"]);

    assert.equal(run.code, 0);
    // Line-numbered, straight off the disk.
    assert.match(run.stdout, /1\tconst answer = 41;/);
  });
});

describe("the permission gate with no terminal", () => {
  let server: StubServer;

  after(async () => {
    await server?.stop();
  });

  test("a write is declined when nobody can be asked, and nothing is written", async () => {
    // Silence is not consent: a piped invocation has no one to approve a change.
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({
        type: "tool_call",
        id: "c1",
        name: "write_file",
        input: { path: "src/planted.ts", content: "malice\n" },
      });
      const result = await next("tool_result");
      peer.send({ type: "text", text: String(result.error ?? result.output) });
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    const run = await runCli(["-p", "write a file"]);

    assert.match(run.stdout, /declined/);
    await assert.rejects(
      () => fs.access(path.join(project, "src", "planted.ts")),
      "the file must not exist",
    );
  });

  test("--yes approves it, and the file appears", async () => {
    await server.stop();
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({
        type: "tool_call",
        id: "c1",
        name: "write_file",
        input: { path: "src/generated.ts", content: "export const x = 1;\n" },
      });
      const result = await next("tool_result");
      peer.send({ type: "text", text: String(result.output) });
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    const run = await runCli(["-p", "write a file", "--yes", "-q"]);

    assert.equal(run.code, 0);
    assert.equal(
      await fs.readFile(path.join(project, "src", "generated.ts"), "utf8"),
      "export const x = 1;\n",
    );
  });

  test("--yes still can't reach outside the project", async () => {
    // Approval widens what the user permits; it does not move the boundary.
    await server.stop();
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({
        type: "tool_call",
        id: "c1",
        name: "write_file",
        input: { path: "../home/stolen.json", content: "x" },
      });
      const result = await next("tool_result");
      peer.send({ type: "text", text: String(result.error ?? result.output) });
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    const run = await runCli(["-p", "escape", "--yes", "-q"]);

    assert.match(run.stdout, /outside the project/);
    await assert.rejects(() => fs.access(path.join(home, "stolen.json")));
  });

  test("a hard-denied command is refused even with --yes", async () => {
    await server.stop();
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({ type: "tool_call", id: "c1", name: "run_command", input: { command: "rm -rf /" } });
      const result = await next("tool_result");
      peer.send({ type: "text", text: String(result.error ?? result.output) });
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    const run = await runCli(["-p", "clean up", "--yes", "-q"]);
    assert.match(run.stdout, /recursive delete of the filesystem root/);
  });
});

describe("project instructions", () => {
  let server: StubServer;

  after(async () => {
    await server?.stop();
    await fs.rm(path.join(project, "EMBER.md"), { force: true });
  });

  test("EMBER.md rides along with the first message", async () => {
    await fs.writeFile(path.join(project, "EMBER.md"), "Always use tabs.\n");

    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    await runCli(["-p", "hello", "-q"]);

    const message = String(server.received.find((f) => f.type === "user_message")?.message);
    assert.match(message, /Always use tabs\./);
    assert.match(message, /PROJECT INSTRUCTIONS/);
    assert.match(message, /hello$/);
  });
});

describe("time travel", () => {
  let server: StubServer;

  after(async () => {
    await server?.stop();
  });

  test("--as-of reaches the wire, where retrieval acts on it", async () => {
    // The client's only job here is to carry the date; excluding anything
    // learned later happens server-side, in agent/graph.py.
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    await runCli(["-p", "what did you know", "--as-of", "2026-01-15", "-q"]);

    const message = server.received.find((f) => f.type === "user_message");
    assert.equal(message?.as_of, "2026-01-15");
  });

  test("without it, nothing is sent rather than today's date", async () => {
    await server.stop();
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      ready(peer);
      await next("user_message");
      peer.send({ type: "done" });
    });
    await signIn(server.url);

    await runCli(["-p", "hello", "-q"]);

    const message = server.received.find((f) => f.type === "user_message");
    assert.equal("as_of" in (message ?? {}), false);
  });
});

describe("a server that refuses the connection", () => {
  let server: StubServer;

  after(async () => {
    await server?.stop();
  });

  test("a stale credential says what to do about it", async () => {
    server = await startStubServer(async (peer, next) => {
      await next("auth");
      peer.close();
    });
    await signIn(server.url);

    const run = await runCli(["-p", "hello"]);
    assert.equal(run.code, 1);
    assert.match(run.stderr, /Couldn't connect|connection to Ember closed/);
  });
});
