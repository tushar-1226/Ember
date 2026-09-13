/**
 * Slash commands.
 *
 * These are the memory surfaces — the reason to run Ember rather than a generic
 * coding CLI — so what's checked is that they say something true and that the
 * numbered follow-ups refer to what the user actually saw.
 */

import assert from "node:assert/strict";
import { describe, test } from "node:test";

import { runSlashCommand, SLASH_COMMANDS, type Recall, type SlashContext } from "../dist/commands/slash.js";

type Calls = { resolved: [string, string][]; reacted: [string, string][] };

function makeContext(overrides: Partial<SlashContext> = {}): {
  context: SlashContext;
  calls: Calls;
  recall: Recall;
} {
  const calls: Calls = { resolved: [], reacted: [] };
  const recall: Recall = { loops: [], nudge: null };

  const api = {
    models: async () => [
      { key: "chat", label: "Ember Chat", ability: "Fast & balanced", description: "", kind: "chat" },
    ],
    openLoops: async () => [
      { id: "l1", description: "email Priya", due_hint: "friday", due_at: null, overdue: false, stated_at: null },
      { id: "l2", description: "renew the domain", due_hint: null, due_at: null, overdue: true, stated_at: null },
    ],
    searchMemories: async (q: string) =>
      q === "nothing"
        ? []
        : [{ memory_id: "m1", memory_type: "semantic", content: "prefers tabs", confidence: 0.9, similarity: 0.82 }],
    threads: async () => [
      { id: "cli-memo-2026-09-13-abc", title: "fix the failing test", updated_at: new Date().toISOString() },
    ],
    resolveLoop: async (id: string, status: string) => {
      calls.resolved.push([id, status]);
      return {};
    },
    reactToNudge: async (id: string, reaction: string) => {
      calls.reacted.push([id, reaction]);
      return {};
    },
  };

  const context: SlashContext = {
    session: { api, root: "/tmp/project" } as never,
    model: "chat",
    tokens: { in: 10, out: 20 },
    memories: [],
    recall,
    setModel: () => {},
    setThread: () => {},
    clear: () => {},
    exit: () => {},
    ...overrides,
  };

  return { context, calls, recall };
}

const run = async (line: string, context: SlashContext): Promise<string[]> =>
  await runSlashCommand(line, context);

describe("help", () => {
  test("every listed command is actually handled", async () => {
    // A command in the list that falls through to the default is a promise the
    // help text makes and the code breaks.
    const { context } = makeContext();
    for (const { name } of SLASH_COMMANDS) {
      const lines = await run(name, context);
      assert.ok(
        !lines.some((line) => line.startsWith("Unknown command")),
        `${name} is listed but unhandled`,
      );
    }
  });

  test("an unknown command points at help rather than failing silently", async () => {
    const { context } = makeContext();
    assert.match((await run("/nope", context))[0]!, /Unknown command/);
  });
});

describe("/search", () => {
  test("a hit reports what was stored and how close it is", async () => {
    const { context } = makeContext();
    const lines = await run("/search editor", context);
    assert.match(lines[0]!, /1 match for "editor"/);
    assert.match(lines[1]!, /prefers tabs/);
    assert.match(lines[1]!, /82%/);
  });

  test("no hits says so rather than showing an empty list", async () => {
    const { context } = makeContext();
    assert.match((await run("/search nothing", context))[0]!, /Nothing stored about/);
  });

  test("an empty query asks for one", async () => {
    const { context } = makeContext();
    assert.match((await run("/search", context))[0]!, /What should I look for/);
  });
});

describe("/loops", () => {
  test("listing numbers them and says how to close one", async () => {
    const { context, recall } = makeContext();
    const lines = await run("/loops", context);
    assert.match(lines[0]!, /2 open/);
    assert.match(lines[1]!, /1\. email Priya {2}\(friday\)/);
    assert.match(lines[2]!, /2\. renew the domain {2}\(overdue\)/);
    assert.equal(recall.loops.length, 2, "the listing should be remembered for follow-ups");
  });

  test("closing by number closes the one that was shown", async () => {
    const { context, calls, recall } = makeContext();
    await run("/loops", context);
    const lines = await run("/loops done 2", context);

    assert.deepEqual(calls.resolved, [["l2", "done"]]);
    assert.match(lines[0]!, /Done: renew the domain/);
    assert.equal(recall.loops.length, 1, "a closed loop shouldn't stay in the numbering");
  });

  test("dropping is distinct from doing", async () => {
    const { context, calls } = makeContext();
    await run("/loops", context);
    assert.match((await run("/loops drop 1", context))[0]!, /Dropped: email Priya/);
    assert.deepEqual(calls.resolved, [["l1", "dropped"]]);
  });

  test("a number nobody saw is refused, not guessed at", async () => {
    const { context, calls } = makeContext();
    await run("/loops", context);
    assert.match((await run("/loops done 9", context))[0]!, /no loop 9/);
    assert.deepEqual(calls.resolved, []);
  });

  test("closing before listing doesn't act on a stale index", async () => {
    const { context, calls } = makeContext();
    assert.match((await run("/loops done 1", context))[0]!, /Run \/loops/);
    assert.deepEqual(calls.resolved, []);
  });
});

describe("/nudge", () => {
  const withNudge = () => {
    const made = makeContext();
    made.recall.nudge = { id: "n1", content: "You said you'd look at the migration." };
    return made;
  };

  test("each reaction is sent, and says what it did to the memory", async () => {
    for (const [input, sent, expected] of [
      ["helpful", "helpful", /keep that one closer/],
      ["not-now", "not_now", /Set aside/],
      ["forget", "forget", /fade from memory/],
    ] as const) {
      const { context, calls } = withNudge();
      const lines = await run(`/nudge ${input}`, context);
      assert.deepEqual(calls.reacted, [["n1", sent]]);
      assert.match(lines[0]!, expected);
    }
  });

  test("a reaction it doesn't understand lists the ones it does", async () => {
    const { context, calls } = withNudge();
    assert.match((await run("/nudge sure", context))[0]!, /helpful.*not-now.*forget/);
    assert.deepEqual(calls.reacted, []);
  });

  test("nothing waiting says so", async () => {
    const { context } = makeContext();
    assert.match((await run("/nudge helpful", context))[0]!, /Nothing waiting/);
  });

  test("a nudge can only be answered once", async () => {
    const { context, calls } = withNudge();
    await run("/nudge helpful", context);
    await run("/nudge forget", context);
    assert.deepEqual(calls.reacted, [["n1", "helpful"]]);
  });
});

describe("threads", () => {
  test("listing shows ids that --resume can take", async () => {
    const { context } = makeContext();
    const lines = await run("/threads", context);
    assert.match(lines[1]!, /cli-memo-2026-09-13-abc/);
    assert.match(lines[1]!, /fix the failing test/);
  });

  test("resuming switches the thread the next message goes to", async () => {
    let switched = "";
    const { context } = makeContext({ setThread: (id) => (switched = id) });
    await run("/resume cli-memo-2026-09-13-abc", context);
    assert.equal(switched, "cli-memo-2026-09-13-abc");
  });

  test("resuming nothing points at the listing", async () => {
    const { context } = makeContext();
    assert.match((await run("/resume", context))[0]!, /\/threads lists them/);
  });
});

describe("before the session is up", () => {
  test("commands that need the backend say so rather than throwing", async () => {
    const { context } = makeContext({ session: null });
    for (const command of ["/search x", "/loops", "/threads", "/model", "/trust"]) {
      assert.match((await run(command, context))[0]!, /Not connected yet/, command);
    }
  });

  test("commands that don't need it still work", async () => {
    const { context } = makeContext({ session: null });
    assert.match((await run("/cost", context))[0]!, /10 in, 20 out/);
    assert.ok((await run("/help", context)).length > 5);
    assert.match((await run("/memory", context))[0]!, /didn't draw on any/);
  });
});
