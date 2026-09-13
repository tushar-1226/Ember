/**
 * `ember threads` — what you were talking about, and where to pick it up.
 *
 * A thread id is the only handle for resuming a conversation, and nobody
 * remembers one. This prints them next to the titles they were given, so
 * --resume becomes a copy rather than a guess.
 */

import { loadConfig } from "@ember-ai/core";

import { Api } from "../api.js";

function ago(iso: string): string {
  const when = new Date(iso.endsWith("Z") ? iso : `${iso}Z`).getTime();
  const minutes = Math.round((Date.now() - when) / 60_000);
  if (Number.isNaN(minutes)) return "";
  if (minutes < 60) return `${minutes}m ago`;
  if (minutes < 60 * 24) return `${Math.round(minutes / 60)}h ago`;
  return `${Math.round(minutes / (60 * 24))}d ago`;
}

export async function threads(limit = 15): Promise<number> {
  const config = await loadConfig();
  if (!config.apiKey) {
    console.error("  Not signed in. Run `ember login`.");
    return 1;
  }

  const list = await new Api(config.apiUrl, config.apiKey).threads();
  if (!list) {
    console.error(`  Couldn't reach Ember at ${config.apiUrl}.`);
    return 1;
  }
  if (list.length === 0) {
    console.log("\n  No conversations yet.\n");
    return 0;
  }

  const shown = list.slice(0, limit);
  const width = Math.max(...shown.map((t) => t.id.length));

  console.log("");
  for (const thread of shown) {
    console.log(`  ${thread.id.padEnd(width)}  ${thread.title}  ${ago(thread.updated_at)}`);
  }
  console.log("");
  console.log("  Continue one with  ember --resume <id>");
  console.log("");
  return 0;
}
