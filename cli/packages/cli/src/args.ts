/**
 * Argument parsing.
 *
 * Hand-rolled and exhaustively tested, because the alternative is a dependency
 * whose behaviour on `ember -p -- --model` I'd have to go and read anyway.
 */

export type Invocation =
  | { command: "help" }
  | { command: "version" }
  | { command: "login" }
  | { command: "logout" }
  | {
      command: "print";
      prompt: string;
      model?: string;
      threadId?: string;
      asOf?: string;
      yes: boolean;
      quiet: boolean;
    }
  | { command: "interactive"; prompt?: string; model?: string; threadId?: string; asOf?: string }
  | { command: "threads" }
  | { command: "error"; message: string };

const FLAGS_WITH_VALUES = new Set([
  "--model",
  "-m",
  "--resume",
  "-r",
  "--prompt",
  "-p",
  "--as-of",
]);

/** A date Ember can travel to: a plain calendar day, not a timestamp. */
function isCalendarDate(value: string): boolean {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().startsWith(value);
}

export function parseArgs(argv: string[]): Invocation {
  const positional: string[] = [];
  const options = new Map<string, string>();
  const switches = new Set<string>();

  for (let i = 0; i < argv.length; i++) {
    const argument = argv[i]!;

    if (argument === "--") {
      // Everything after -- is text, even if it looks like a flag.
      positional.push(...argv.slice(i + 1));
      break;
    }

    if (FLAGS_WITH_VALUES.has(argument)) {
      const value = argv[i + 1];
      if (value === undefined || value.startsWith("-")) {
        // -p with nothing after it means "read the prompt from the
        // positionals", which is how `ember -p "do the thing"` also parses.
        switches.add(argument);
        continue;
      }
      options.set(argument, value);
      i++;
      continue;
    }

    if (argument.startsWith("--") && argument.includes("=")) {
      const split = argument.indexOf("=");
      options.set(argument.slice(0, split), argument.slice(split + 1));
      continue;
    }

    if (argument.startsWith("-")) {
      switches.add(argument);
      continue;
    }

    positional.push(argument);
  }

  if (switches.has("--help") || switches.has("-h")) return { command: "help" };
  if (switches.has("--version") || switches.has("-v")) return { command: "version" };

  const sub = positional[0];
  if (sub === "login") return { command: "login" };
  if (sub === "logout") return { command: "logout" };
  if (sub === "threads") return { command: "threads" };

  const model = options.get("--model") ?? options.get("-m");
  const threadId = options.get("--resume") ?? options.get("-r");

  const asOf = options.get("--as-of");
  if (asOf !== undefined && !isCalendarDate(asOf)) {
    return { command: "error", message: "--as-of takes a date like 2026-01-15." };
  }

  const printFlag = switches.has("-p") || switches.has("--print") || switches.has("--prompt");
  const inlinePrompt = options.get("--prompt") ?? options.get("-p");
  const prompt = inlinePrompt ?? positional.join(" ");

  if (printFlag || inlinePrompt !== undefined) {
    if (!prompt) return { command: "error", message: "-p needs a prompt." };
    return {
      command: "print",
      prompt,
      ...(model ? { model } : {}),
      ...(threadId ? { threadId } : {}),
      ...(asOf ? { asOf } : {}),
      yes: switches.has("--yes") || switches.has("-y"),
      quiet: switches.has("--quiet") || switches.has("-q"),
    };
  }

  return {
    command: "interactive",
    ...(prompt ? { prompt } : {}),
    ...(model ? { model } : {}),
    ...(threadId ? { threadId } : {}),
    ...(asOf ? { asOf } : {}),
  };
}

export const HELP = `
  ember — a coding agent that remembers

  Usage
    ember                     start a session in this directory
    ember "fix the failing test"
                              start a session and ask straight away
    ember -p "summarize src/" print one reply and exit
    ember threads             list recent conversations
    ember login               connect this machine to your account
    ember logout              forget the credential on this machine

  Options
    -m, --model <key>         model to use (see /model in a session)
    -r, --resume <thread>     continue an earlier conversation
        --as-of <date>        answer as Ember stood on that day (2026-01-15)
    -y, --yes                 with -p: approve tools instead of declining them
    -q, --quiet               with -p: only the reply, no commentary
    -h, --help                this
    -v, --version             version

  In a session
    esc                       interrupt the current turn
    ctrl-c                    interrupt, then leave
    /help                     list the slash commands

  Files
    EMBER.md                  standing instructions for this project
    .ember/settings.json      permission rules, committed with the repo
    ~/.ember/config.json      this machine's credential
`;
