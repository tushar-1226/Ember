/**
 * The connection's frame handling.
 *
 * Driven through a stand-in socket rather than a real server, because what's
 * worth testing here is the protocol logic: that a tool_call is executed and
 * answered, that a turn ends when it should, and that a rejected credential
 * isn't retried forever.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import {
  AgentConnection,
  CLOSE_UNAUTHORIZED,
  PROTOCOL_VERSION,
  TOOL_NAMES,
  type ToolOutcome,
} from "../dist/index.js";

/** Just enough of a WebSocket for the connection to drive. */
class FakeSocket {
  readyState = 1;
  sent: Record<string, unknown>[] = [];
  onopen: (() => void) | null = null;
  onmessage: ((event: { data: string }) => void) | null = null;
  onerror: (() => void) | null = null;
  onclose: ((event: { code: number; reason: string }) => void) | null = null;

  send(data: string): void {
    this.sent.push(JSON.parse(data) as Record<string, unknown>);
  }

  close(): void {
    this.readyState = 3;
    this.onclose?.({ code: 1000, reason: "" });
  }

  // --- driving it from a test ---
  open(): void {
    this.onopen?.();
  }

  deliver(frame: unknown): void {
    this.onmessage?.({ data: JSON.stringify(frame) });
  }

  drop(code: number, reason = ""): void {
    this.readyState = 3;
    this.onclose?.({ code, reason });
  }

  sentOfType(type: string): Record<string, unknown>[] {
    return this.sent.filter((f) => f.type === type);
  }
}

type Harness = {
  connection: AgentConnection;
  socket: FakeSocket;
  executed: { name: string; input: Record<string, unknown> }[];
};

async function connect(
  outcome: (name: string) => ToolOutcome = () => ({ output: "ok" }),
  options: { maxRetries?: number } = {},
): Promise<Harness> {
  const socket = new FakeSocket();
  const executed: Harness["executed"] = [];

  const executor = {
    async execute(name: string, input: Record<string, unknown>): Promise<ToolOutcome> {
      executed.push({ name, input });
      return outcome(name);
    },
  };

  const connection = new AgentConnection({
    apiUrl: "http://localhost:8080",
    apiKey: "emb_sk_test",
    executor: executor as never,
    maxRetries: options.maxRetries ?? 0,
    createSocket: () => socket as never,
  });

  const ready = connection.connect();
  socket.open();
  socket.deliver({ type: "ready", protocol: PROTOCOL_VERSION, user_id: "u-1", tools: [] });
  await ready;

  return { connection, socket, executed };
}

describe("handshake", () => {
  test("the first frame authenticates with the protocol version", async () => {
    const { socket } = await connect();
    assert.deepEqual(socket.sent[0], {
      type: "auth",
      token: "emb_sk_test",
      protocol: PROTOCOL_VERSION,
    });
  });

  test("the manifest is kept for callers to inspect", async () => {
    const { connection } = await connect();
    assert.equal(connection.manifest?.user_id, "u-1");
  });

  test("a rejected credential fails the connect with advice", async () => {
    const socket = new FakeSocket();
    const connection = new AgentConnection({
      apiUrl: "http://localhost:8080",
      apiKey: "emb_sk_stale",
      executor: { execute: async () => ({ output: "" }) } as never,
      createSocket: () => socket as never,
    });
    const attempt = connection.connect();
    socket.open();
    socket.drop(CLOSE_UNAUTHORIZED, "Authentication failed.");
    await assert.rejects(attempt, /ember login/);
  });
});

describe("a turn", () => {
  test("text accumulates and the turn resolves on done", async () => {
    const { connection, socket } = await connect();
    const chunks: string[] = [];
    const turn = connection.ask("hi");

    socket.deliver({ type: "text", text: "Hel" });
    socket.deliver({ type: "text", text: "lo" });
    socket.deliver({ type: "done", tokens_in: 10, tokens_out: 2 });

    const result = await turn;
    assert.equal(result.text, "Hello");
    assert.equal(result.tokensIn, 10);
    assert.equal(result.tokensOut, 2);
    assert.equal(result.cancelled, false);
    assert.equal(chunks.length, 0);
  });

  test("a tool call is executed here and answered", async () => {
    const { connection, socket, executed } = await connect(() => ({ output: "# Ember" }));
    const turn = connection.ask("read the readme");

    socket.deliver({ type: "tool_call", id: "c1", name: "read_file", input: { path: "README.md" } });
    // The result has to go back before the server can continue the turn.
    await new Promise((resolve) => setImmediate(resolve));

    assert.deepEqual(executed[0], { name: "read_file", input: { path: "README.md" } });
    assert.deepEqual(socket.sentOfType("tool_result")[0], {
      type: "tool_result",
      id: "c1",
      output: "# Ember",
    });

    socket.deliver({ type: "done" });
    await turn;
  });

  test("a refused tool is reported back as an error, not silence", async () => {
    const { connection, socket } = await connect(() => ({ error: "the user declined this." }));
    const turn = connection.ask("delete everything");

    socket.deliver({ type: "tool_call", id: "c1", name: "run_command", input: { command: "rm -rf ." } });
    await new Promise((resolve) => setImmediate(resolve));

    assert.deepEqual(socket.sentOfType("tool_result")[0], {
      type: "tool_result",
      id: "c1",
      error: "the user declined this.",
    });
    socket.deliver({ type: "done" });
    await turn;
  });

  test("an executor that throws still answers the server", async () => {
    // The server is parked on a future. Leaving it unanswered hangs the turn
    // until the server's timeout, which looks like the model stalling.
    const socket = new FakeSocket();
    const connection = new AgentConnection({
      apiUrl: "http://localhost:8080",
      apiKey: "emb_sk_test",
      executor: {
        execute: () => {
          throw new Error("executor blew up");
        },
      } as never,
      createSocket: () => socket as never,
    });
    const ready = connection.connect();
    socket.open();
    socket.deliver({ type: "ready", protocol: PROTOCOL_VERSION, user_id: "u-1", tools: [] });
    await ready;

    const turn = connection.ask("go");
    socket.deliver({ type: "tool_call", id: "c1", name: "read_file", input: {} });
    await new Promise((resolve) => setImmediate(resolve));

    assert.match(String(socket.sentOfType("tool_result")[0]?.error), /executor blew up/);
    socket.deliver({ type: "done" });
    await turn;
  });

  test("events reach the caller as they stream", async () => {
    const seen: string[] = [];
    const socket = new FakeSocket();
    const connection = new AgentConnection({
      apiUrl: "http://localhost:8080",
      apiKey: "emb_sk_test",
      executor: { execute: async () => ({ output: "ok" }) } as never,
      createSocket: () => socket as never,
      events: {
        text: (chunk) => seen.push(`text:${chunk}`),
        serverToolStart: (name) => seen.push(`server:${name}`),
        toolCall: (call) => seen.push(`call:${call.name}`),
        memory: (memories) => seen.push(`memory:${memories.length}`),
        error: (message) => seen.push(`error:${message}`),
      },
    });
    const ready = connection.connect();
    socket.open();
    socket.deliver({ type: "ready", protocol: PROTOCOL_VERSION, user_id: "u-1", tools: [] });
    await ready;

    const turn = connection.ask("go");
    socket.deliver({ type: "tool_start", name: "google_search", input: { q: "x" } });
    socket.deliver({ type: "text", text: "hi" });
    socket.deliver({ type: "tool_call", id: "c1", name: "list_dir", input: {} });
    socket.deliver({ type: "memory_used", memories: [{ id: "m1" }] });
    socket.deliver({ type: "error", message: "model degraded" });
    socket.deliver({ type: "done" });
    await turn;

    assert.deepEqual(seen, [
      "server:google_search",
      "text:hi",
      "call:list_dir",
      "memory:1",
      "error:model degraded",
    ]);
  });

  test("two turns at once is a caller error, not a silent overlap", async () => {
    const { connection, socket } = await connect();
    const first = connection.ask("one");
    await assert.rejects(connection.ask("two"), /already running/);
    socket.deliver({ type: "done" });
    await first;
  });
});

describe("interrupting", () => {
  test("cancel sends a cancel frame and the turn reports it", async () => {
    const { connection, socket } = await connect();
    const turn = connection.ask("something long");

    connection.cancel();
    assert.equal(socket.sentOfType("cancel").length, 1);

    socket.deliver({ type: "cancelled" });
    const result = await turn;
    assert.equal(result.cancelled, true);
  });

  test("closing resolves a turn rather than leaving the caller hanging", async () => {
    const { connection } = await connect();
    const turn = connection.ask("something long");
    connection.close();
    assert.equal((await turn).cancelled, true);
  });
});

describe("a dropped connection", () => {
  test("a network drop ends the turn with an explanation", async () => {
    const { connection, socket } = await connect();
    const turn = connection.ask("go");
    socket.drop(1006, "");
    const result = await turn;
    assert.match(String(result.error), /connection to Ember closed/);
  });

  test("a rejected credential is not retried", async () => {
    // Retrying a decision just fails again, more slowly, and buries the one
    // message that would tell the user what to do.
    const closes: boolean[] = [];
    const socket = new FakeSocket();
    const connection = new AgentConnection({
      apiUrl: "http://localhost:8080",
      apiKey: "emb_sk_revoked",
      executor: { execute: async () => ({ output: "" }) } as never,
      maxRetries: 5,
      createSocket: () => socket as never,
      events: { closed: (info) => closes.push(info.willRetry) },
    });
    const ready = connection.connect();
    socket.open();
    socket.deliver({ type: "ready", protocol: PROTOCOL_VERSION, user_id: "u-1", tools: [] });
    await ready;

    socket.drop(CLOSE_UNAUTHORIZED, "Authentication failed.");
    assert.deepEqual(closes, [false]);
  });

  test("an ordinary drop is retried", async () => {
    const closes: boolean[] = [];
    const socket = new FakeSocket();
    const connection = new AgentConnection({
      apiUrl: "http://localhost:8080",
      apiKey: "emb_sk_test",
      executor: { execute: async () => ({ output: "" }) } as never,
      maxRetries: 3,
      createSocket: () => socket as never,
      events: { closed: (info) => closes.push(info.willRetry) },
    });
    const ready = connection.connect();
    socket.open();
    socket.deliver({ type: "ready", protocol: PROTOCOL_VERSION, user_id: "u-1", tools: [] });
    await ready;

    socket.drop(1006, "");
    assert.deepEqual(closes, [true]);
    connection.close();
  });
});

describe("contract drift", () => {
  test("a server expecting tools this client lacks says so", async () => {
    // The alternative is every call to the unknown tool failing one at a time,
    // which reads like the model misbehaving rather than a stale install.
    const gaps: string[][] = [];
    const socket = new FakeSocket();
    const connection = new AgentConnection({
      apiUrl: "http://localhost:8080",
      apiKey: "emb_sk_test",
      executor: { execute: async () => ({ output: "" }) } as never,
      createSocket: () => socket as never,
      events: { contractGap: (missing) => gaps.push(missing) },
    });
    const ready = connection.connect();
    socket.open();
    socket.deliver({
      type: "ready",
      protocol: PROTOCOL_VERSION,
      user_id: "u-1",
      tools: [{ name: "read_file" }, { name: "apply_patch" }, { name: "notebook_edit" }],
    });
    await ready;
    assert.deepEqual(gaps, [["apply_patch", "notebook_edit"]]);
  });

  test("a matching manifest says nothing", async () => {
    const gaps: string[][] = [];
    const socket = new FakeSocket();
    const connection = new AgentConnection({
      apiUrl: "http://localhost:8080",
      apiKey: "emb_sk_test",
      executor: { execute: async () => ({ output: "" }) } as never,
      createSocket: () => socket as never,
      events: { contractGap: (missing) => gaps.push(missing) },
    });
    const ready = connection.connect();
    socket.open();
    socket.deliver({
      type: "ready",
      protocol: PROTOCOL_VERSION,
      user_id: "u-1",
      tools: TOOL_NAMES.map((name) => ({ name })),
    });
    await ready;
    assert.deepEqual(gaps, []);
  });
});
