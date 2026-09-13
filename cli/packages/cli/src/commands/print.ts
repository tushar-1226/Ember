/**
 * `ember -p "…"` — one turn, no interface.
 *
 * For pipes, scripts and CI. The reply goes to stdout and nothing else does, so
 * `ember -p "..." > out.md` produces exactly the reply; the running commentary
 * goes to stderr where it can be discarded independently.
 *
 * Nothing here can ask a question, so by default anything that would change the
 * machine is declined. `--yes` removes that, and says so.
 */

import { startSession, withProjectContext, NotSignedIn } from "../session.js";
import { describeTool } from "../ui/Transcript.js";

export type PrintOptions = {
  prompt: string;
  cwd: string;
  model?: string | undefined;
  threadId?: string | undefined;
  /** Answer as Ember stood on this day, not today. */
  asOf?: string | undefined;
  /** Approve every tool the permission rules don't outright deny. */
  yes: boolean;
  quiet: boolean;
};

export async function print(options: PrintOptions): Promise<number> {
  const log = (line: string) => {
    if (!options.quiet) process.stderr.write(`${line}\n`);
  };

  let session;
  try {
    session = await startSession({
      cwd: options.cwd,
      ...(options.threadId ? { threadId: options.threadId } : {}),
      approve: async (request) => {
        if (options.yes) {
          log(`  approved: ${describeTool(request.tool, request.input)}`);
          return "session";
        }
        log(`  declined (no tty): ${describeTool(request.tool, request.input)}`);
        return "deny";
      },
      events: {
        text: (chunk) => process.stdout.write(chunk),
        toolCall: ({ name, input }) => log(`  ${describeTool(name, input)}`),
        error: (message) => log(`  ${message}`),
      },
    });
  } catch (e) {
    process.stderr.write(`${e instanceof NotSignedIn ? e.message : (e as Error).message}\n`);
    return 1;
  }

  try {
    await session.connection.connect();
  } catch (e) {
    process.stderr.write(`${(e as Error).message}\n`);
    return 1;
  }

  const result = await session.connection.ask(
    withProjectContext(options.prompt, session.context),
    {
      thread_id: session.threadId,
      ...(options.model ? { model_key: options.model } : {}),
      ...(options.asOf ? { as_of: options.asOf } : {}),
    },
  );

  session.connection.close();
  process.stdout.write("\n");

  if (result.error) {
    process.stderr.write(`${result.error}\n`);
    return 1;
  }
  return result.cancelled ? 130 : 0;
}
