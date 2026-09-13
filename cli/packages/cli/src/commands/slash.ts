/**
 * Slash commands.
 *
 * Kept out of the UI and returning plain lines of text, so each one is a
 * function of the session rather than a mutation of the view. Adding one means
 * adding a case here and a row in SLASH_COMMANDS, and nothing else.
 *
 * Most of these exist because Ember remembers. A generic coding CLI has no use
 * for /search or /loops, and that difference is the reason to run this one.
 */

import { trustProject, type UsedMemory } from "@ember-ai/core";

import type { Nudge, OpenLoop, Reaction } from "../api.js";
import type { Session } from "../session.js";

/**
 * What the last listing showed, so a follow-up can say "the second one".
 * Mutable and owned by the caller: numbering is a property of the conversation,
 * not of any single command.
 */
export type Recall = {
  loops: OpenLoop[];
  nudge: Nudge;
};

export type SlashContext = {
  session: Session | null;
  model: string;
  tokens: { in: number; out: number };
  /** What the last reply drew on, for /memory. */
  memories: UsedMemory[];
  recall: Recall;
  setModel(key: string): void;
  setThread(id: string): void;
  clear(): void;
  exit(): void;
};

export const SLASH_COMMANDS = [
  { name: "/help", summary: "list these commands" },
  { name: "/model", summary: "show or change the model" },
  { name: "/memory", summary: "what the last answer drew on" },
  { name: "/search", summary: "search everything Ember knows about you" },
  { name: "/loops", summary: "what you said you'd do; /loops done 2 to close one" },
  { name: "/nudge", summary: "answer the last nudge: helpful, not-now, forget" },
  { name: "/threads", summary: "recent conversations; /resume <id> to continue one" },
  { name: "/trust", summary: "let this project's settings grant permissions" },
  { name: "/cost", summary: "tokens used this session" },
  { name: "/clear", summary: "clear the transcript" },
  { name: "/exit", summary: "leave" },
] as const;

function help(): string[] {
  const width = Math.max(...SLASH_COMMANDS.map((c) => c.name.length));
  return SLASH_COMMANDS.map((c) => `${c.name.padEnd(width)}  ${c.summary}`);
}

function whenDue(loop: OpenLoop): string {
  if (loop.overdue) return "overdue";
  if (loop.due_at) return new Date(loop.due_at).toLocaleDateString();
  return loop.due_hint ?? "no date";
}

function ago(iso: string): string {
  const minutes = Math.round((Date.now() - new Date(iso.endsWith("Z") ? iso : `${iso}Z`).getTime()) / 60_000);
  if (Number.isNaN(minutes)) return "";
  if (minutes < 60) return `${minutes}m ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)}h ago`;
  return `${Math.round(minutes / (60 * 24))}d ago`;
}

function truncate(text: string, limit: number): string {
  return text.length > limit ? `${text.slice(0, limit)}…` : text;
}

const REACTIONS: Record<string, Reaction> = {
  helpful: "helpful",
  yes: "helpful",
  "not-now": "not_now",
  not_now: "not_now",
  later: "not_now",
  forget: "forget",
};

export function runSlashCommand(
  line: string,
  context: SlashContext,
): string[] | Promise<string[]> {
  const [command, ...rest] = line.trim().split(/\s+/);
  const argument = rest.join(" ");
  const { session, recall } = context;

  // Everything below this point needs a connection; say so once.
  const needsSession = !["/help", "/?", "/clear", "/exit", "/quit", "/cost", "/memory"].includes(
    command ?? "",
  );
  if (needsSession && !session) return ["Not connected yet."];

  switch (command) {
    case "/help":
    case "/?":
      return help();

    case "/clear":
      context.clear();
      return [];

    case "/exit":
    case "/quit":
      context.exit();
      return [];

    case "/cost":
      return [
        `${context.tokens.in} in, ${context.tokens.out} out this session.`,
        "Full usage lives in the web dashboard.",
      ];

    case "/memory": {
      if (context.memories.length === 0) {
        return ["The last answer didn't draw on any stored memory."];
      }
      return [
        `Drew on ${context.memories.length} memor${context.memories.length === 1 ? "y" : "ies"}:`,
        ...context.memories.map((m) => `  · [${m.memory_type}] ${m.content}`),
      ];
    }

    case "/search": {
      if (!argument) return ["What should I look for? /search <query>"];
      return session!.api.searchMemories(argument).then((results) => {
        if (!results) return ["Couldn't reach your memories."];
        if (results.length === 0) return [`Nothing stored about "${argument}".`];
        return [
          `${results.length} match${results.length === 1 ? "" : "es"} for "${argument}":`,
          ...results.map(
            (m) => `  · [${m.memory_type}] ${truncate(m.content, 90)}  (${Math.round(m.similarity * 100)}%)`,
          ),
        ];
      });
    }

    case "/model": {
      if (argument) {
        context.setModel(argument);
        return [`Using ${argument} for the next message.`];
      }
      return session!.api.models().then((models) => {
        if (!models) return ["Couldn't reach the model list."];
        return [
          `Current: ${context.model}`,
          ...models.map((m) => `  ${m.key.padEnd(12)} ${m.label} — ${m.ability}`),
          "Change it with /model <key>.",
        ];
      });
    }

    case "/loops": {
      const [verb, which] = rest;

      if (verb === "done" || verb === "drop") {
        const index = Number(which);
        const loop = recall.loops[index - 1];
        if (!loop) {
          return [`There's no loop ${which ?? ""}. Run /loops to see the list.`];
        }
        const status = verb === "done" ? "done" : "dropped";
        return session!.api.resolveLoop(loop.id, status).then((ok) => {
          if (!ok) return ["Couldn't close that one."];
          recall.loops = recall.loops.filter((l) => l.id !== loop.id);
          return [`${verb === "done" ? "Done" : "Dropped"}: ${loop.description}`];
        });
      }

      return session!.api.openLoops().then((loops) => {
        if (!loops) return ["Couldn't reach your open loops."];
        recall.loops = loops;
        if (loops.length === 0) return ["Nothing outstanding."];
        return [
          `${loops.length} open:`,
          ...loops.map((loop, i) => `  ${i + 1}. ${loop.description}  (${whenDue(loop)})`),
          "Close one with /loops done <n>, or /loops drop <n>.",
        ];
      });
    }

    case "/nudge": {
      if (!recall.nudge) return ["Nothing waiting."];
      const reaction = REACTIONS[argument.toLowerCase()];
      if (!reaction) {
        return ["Say how it landed: /nudge helpful, /nudge not-now, or /nudge forget."];
      }
      const nudge = recall.nudge;
      return session!.api.reactToNudge(nudge.id, reaction).then((ok) => {
        if (!ok) return ["Couldn't record that."];
        recall.nudge = null;
        // Each reaction moves the underlying memory, so say what it did.
        return [
          reaction === "helpful"
            ? "Noted — Ember will keep that one closer to hand."
            : reaction === "forget"
              ? "Released. It'll fade from memory."
              : "Set aside.",
        ];
      });
    }

    case "/threads": {
      return session!.api.threads().then((list) => {
        if (!list) return ["Couldn't reach your conversations."];
        if (list.length === 0) return ["No conversations yet."];
        const shown = list.slice(0, 10);
        const width = Math.max(...shown.map((t) => t.id.length));
        return [
          "Recent conversations:",
          ...shown.map((t) => `  ${t.id.padEnd(width)}  ${truncate(t.title, 40)}  ${ago(t.updated_at)}`),
          "Continue one with /resume <id>.",
        ];
      });
    }

    case "/resume": {
      if (!argument) return ["Which one? /threads lists them."];
      context.setThread(argument);
      return [`Continuing ${argument}. What Ember remembers of it comes back with the next message.`];
    }

    case "/trust": {
      return trustProject(session!.root).then(() => [
        `Trusted ${session!.root}.`,
        "Its .ember/settings.json can grant permissions from the next session.",
      ]);
    }

    default:
      return [`Unknown command ${command}. Try /help.`];
  }
}
