/**
 * The scrollback.
 *
 * Everything here is finished and immutable, which is what lets Ink print it
 * once with <Static> and never redraw it. The practical consequence is that a
 * long session doesn't get slower, and the transcript left behind in the
 * terminal is the real record rather than a repainted approximation.
 */

import { Box, Text } from "ink";
import React from "react";

import type { UsedMemory } from "@ember-ai/core";

import { theme } from "../theme.js";
import { Markdown } from "./Markdown.js";

export type Item =
  | { kind: "user"; id: number; text: string }
  | { kind: "assistant"; id: number; text: string }
  | { kind: "tool"; id: number; label: string; detail: string; status: ToolStatus }
  | { kind: "notice"; id: number; text: string; tone: "info" | "warn" }
  | { kind: "memory"; id: number; memories: UsedMemory[] };

export type ToolStatus = "ok" | "error" | "declined";

/** One line describing what a tool call is about to do. */
export function describeTool(name: string, input: Record<string, unknown>): string {
  const path = typeof input.path === "string" ? input.path : "";
  switch (name) {
    case "read_file":
      return `read ${path}`;
    case "list_dir":
      return `list ${path || "."}`;
    case "write_file":
      return `write ${path}`;
    case "edit_file":
      return `edit ${path}`;
    case "grep":
      return `grep /${String(input.pattern ?? "")}/${path && path !== "." ? ` in ${path}` : ""}`;
    case "glob":
      return `find ${String(input.pattern ?? "")}`;
    case "run_command":
      return String(input.command ?? "");
    default:
      return name;
  }
}

/**
 * A tool's result, reduced to something that fits on one line. The full output
 * went to the model; the user needs to know it happened and roughly what came
 * back, not to read it again.
 */
export function summarizeResult(output: string): { detail: string; status: ToolStatus } {
  const trimmed = output.trim();
  if (trimmed.startsWith("Error:")) {
    return { detail: trimmed.slice("Error:".length).trim().split("\n")[0] ?? "failed", status: "error" };
  }

  const exit = /^exit (\d+)/.exec(trimmed);
  if (exit) {
    const code = Number(exit[1]);
    const lines = trimmed.split("\n").length - 1;
    return {
      detail: code === 0 ? `ok${lines > 0 ? `, ${lines} lines` : ""}` : `exit ${code}`,
      status: code === 0 ? "ok" : "error",
    };
  }

  const first = trimmed.split("\n")[0] ?? "";
  const lines = trimmed.split("\n").length;
  if (lines > 1) return { detail: `${lines} lines`, status: "ok" };
  return { detail: first.length > 60 ? `${first.slice(0, 60)}…` : first, status: "ok" };
}

function ToolLine({ item }: { item: Extract<Item, { kind: "tool" }> }): React.ReactElement {
  // Status is carried by the glyph, not by colour: this transcript gets piped
  // into files and read over ssh with every colour scheme there is.
  const glyph = item.status === "ok" ? "✓" : item.status === "declined" ? "–" : "✗";
  return (
    <Box>
      <Text color={theme.muted}>{`  ${glyph} `}</Text>
      <Text>{item.label}</Text>
      {item.detail ? <Text color={theme.faint}>{`  ${item.detail}`}</Text> : null}
    </Box>
  );
}

function MemoryLine({ memories }: { memories: UsedMemory[] }): React.ReactElement {
  // Why Ember answered the way it did. This is the thing a generic coding CLI
  // can't show, so it's worth the line.
  return (
    <Box flexDirection="column" marginTop={1}>
      <Text color={theme.faint}>{`  drew on ${memories.length} memor${memories.length === 1 ? "y" : "ies"}:`}</Text>
      {memories.slice(0, 3).map((memory) => (
        <Text key={memory.id} color={theme.faint}>
          {`    · ${memory.content.length > 70 ? `${memory.content.slice(0, 70)}…` : memory.content}`}
        </Text>
      ))}
      {memories.length > 3 ? (
        <Text color={theme.faint}>{`    · and ${memories.length - 3} more — /memory to see them`}</Text>
      ) : null}
    </Box>
  );
}

export function TranscriptItem({ item }: { item: Item }): React.ReactElement | null {
  switch (item.kind) {
    case "user":
      return (
        <Box marginTop={1}>
          <Text color={theme.muted}>{"› "}</Text>
          <Text>{item.text}</Text>
        </Box>
      );

    case "assistant":
      return (
        <Box marginTop={1} flexDirection="column">
          <Markdown>{item.text}</Markdown>
        </Box>
      );

    case "tool":
      return <ToolLine item={item} />;

    case "memory":
      return <MemoryLine memories={item.memories} />;

    case "notice":
      return (
        <Box marginTop={1}>
          <Text color={item.tone === "warn" ? theme.muted : theme.faint}>
            {item.tone === "warn" ? "! " : "  "}
            {item.text}
          </Text>
        </Box>
      );
  }
}
