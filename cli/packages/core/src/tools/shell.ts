/**
 * Running commands.
 *
 * The approval gate in permissions.ts is what actually keeps this safe; this
 * module's job is to run the command honestly and come back with something the
 * model can act on — including when it fails, which is most of the interesting
 * cases (a failing test, a type error, a merge conflict).
 */

import { spawn } from "node:child_process";

export const MAX_OUTPUT_CHARS = 30_000;
export const DEFAULT_TIMEOUT_MS = 120_000;
export const MAX_TIMEOUT_MS = 600_000;

export type CommandResult = {
  output: string;
  exitCode: number | null;
  timedOut: boolean;
};

export function runCommand(
  cwd: string,
  command: string,
  timeoutMs = DEFAULT_TIMEOUT_MS,
  signal?: AbortSignal,
): Promise<CommandResult> {
  return new Promise((resolve) => {
    const child = spawn(command, {
      cwd,
      shell: true,
      // Long output is capped below, but a command that prompts would hang
      // forever with an inherited stdin, so it gets nothing to read.
      stdio: ["ignore", "pipe", "pipe"],
      env: { ...process.env, EMBER: "1" },
    });

    let out = "";
    let timedOut = false;
    let settled = false;

    const collect = (chunk: Buffer) => {
      if (out.length < MAX_OUTPUT_CHARS * 2) out += chunk.toString("utf8");
    };
    child.stdout.on("data", collect);
    child.stderr.on("data", collect);

    const timer = setTimeout(() => {
      timedOut = true;
      // SIGTERM first so the process can clean up; SIGKILL if it won't go.
      child.kill("SIGTERM");
      setTimeout(() => child.kill("SIGKILL"), 2_000).unref();
    }, Math.min(timeoutMs, MAX_TIMEOUT_MS));

    const onAbort = () => child.kill("SIGTERM");
    signal?.addEventListener("abort", onAbort, { once: true });

    const finish = (exitCode: number | null) => {
      if (settled) return;
      settled = true;
      clearTimeout(timer);
      signal?.removeEventListener("abort", onAbort);
      resolve({ output: out, exitCode, timedOut });
    };

    child.on("error", (e) => {
      out += `\n${e.message}`;
      finish(null);
    });
    child.on("close", finish);
  });
}

/** The command result as the model should read it. */
export function formatCommandResult(result: CommandResult, timeoutMs: number): string {
  let body = result.output.trim();
  if (body.length > MAX_OUTPUT_CHARS) {
    // Keep the tail: the error is almost always at the end.
    body = `[earlier output trimmed]\n${body.slice(body.length - MAX_OUTPUT_CHARS)}`;
  }
  if (body === "") body = "(no output)";

  if (result.timedOut) {
    return `Error: timed out after ${Math.round(timeoutMs / 1000)}s and was killed.\n${body}`;
  }
  return `exit ${result.exitCode ?? "unknown"}\n${body}`;
}
