#!/usr/bin/env node
/**
 * Entry point.
 *
 * Dispatch only: each command owns its own presentation, because a device-code
 * login and a full-screen session want genuinely different things from the
 * terminal.
 */

import { render } from "ink";
import React from "react";

import { HELP, parseArgs } from "./args.js";
import { login, logout } from "./commands/login.js";
import { threads } from "./commands/threads.js";
import { print } from "./commands/print.js";
import { App } from "./ui/App.js";

const VERSION = "0.1.0";

async function main(): Promise<number> {
  const invocation = parseArgs(process.argv.slice(2));

  switch (invocation.command) {
    case "help":
      console.log(HELP);
      return 0;

    case "version":
      console.log(VERSION);
      return 0;

    case "error":
      console.error(`  ${invocation.message}`);
      console.error("  ember --help");
      return 2;

    case "login":
      return login();

    case "logout":
      return logout();

    case "threads":
      return threads();

    case "print":
      return print({
        prompt: invocation.prompt,
        cwd: process.cwd(),
        model: invocation.model,
        threadId: invocation.threadId,
        asOf: invocation.asOf,
        yes: invocation.yes,
        quiet: invocation.quiet,
      });

    case "interactive": {
      if (!process.stdin.isTTY) {
        // Without a tty there's nobody to approve a tool or type a follow-up.
        // Say so plainly instead of rendering an interface into a pipe.
        console.error("  No terminal attached. Use `ember -p \"…\"` for a single reply.");
        return 2;
      }
      const app = render(
        <App
          options={{
            cwd: process.cwd(),
            model: invocation.model,
            threadId: invocation.threadId,
            asOf: invocation.asOf,
            initialPrompt: invocation.prompt,
          }}
        />,
      );
      await app.waitUntilExit();
      return 0;
    }
  }
}

main().then(
  (code) => {
    process.exitCode = code;
  },
  (error: unknown) => {
    console.error(`  ${(error as Error).message}`);
    process.exitCode = 1;
  },
);
