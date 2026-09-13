/**
 * Just enough Markdown for a terminal.
 *
 * Deliberately not a full renderer. The model writes prose, code blocks, lists
 * and the occasional heading; anything more elaborate reads worse in a terminal
 * than the raw text would. Colour stays out of it entirely — structure is shown
 * with weight, indentation and a gutter, so the transcript still makes sense
 * piped to a file or read in someone else's colour scheme.
 *
 * It also has to cope with half-written input, because this renders while the
 * reply is still streaming: an unterminated code fence is normal, not an error.
 */

import { Box, Text } from "ink";
import React from "react";

import { theme } from "../theme.js";

type Block =
  | { kind: "paragraph"; text: string }
  | { kind: "heading"; text: string }
  | { kind: "list"; marker: string; text: string; indent: number }
  | { kind: "quote"; text: string }
  | { kind: "code"; language: string; lines: string[]; open: boolean };

export function parseBlocks(markdown: string): Block[] {
  const blocks: Block[] = [];
  const lines = markdown.split("\n");

  let paragraph: string[] = [];
  const flush = () => {
    if (paragraph.length > 0) {
      blocks.push({ kind: "paragraph", text: paragraph.join("\n") });
      paragraph = [];
    }
  };

  for (let i = 0; i < lines.length; i++) {
    const line = lines[i]!;
    const fence = /^\s*```(\S*)\s*$/.exec(line);

    if (fence) {
      flush();
      const body: string[] = [];
      let closed = false;
      i++;
      for (; i < lines.length; i++) {
        if (/^\s*```\s*$/.test(lines[i]!)) {
          closed = true;
          break;
        }
        body.push(lines[i]!);
      }
      blocks.push({ kind: "code", language: fence[1] ?? "", lines: body, open: !closed });
      continue;
    }

    const heading = /^(#{1,6})\s+(.*)$/.exec(line);
    if (heading) {
      flush();
      blocks.push({ kind: "heading", text: heading[2] ?? "" });
      continue;
    }

    const list = /^(\s*)([-*+]|\d+\.)\s+(.*)$/.exec(line);
    if (list) {
      flush();
      blocks.push({
        kind: "list",
        indent: Math.floor((list[1] ?? "").length / 2),
        marker: /\d/.test(list[2] ?? "") ? (list[2] ?? "") : "-",
        text: list[3] ?? "",
      });
      continue;
    }

    const quote = /^\s*>\s?(.*)$/.exec(line);
    if (quote) {
      flush();
      blocks.push({ kind: "quote", text: quote[1] ?? "" });
      continue;
    }

    if (line.trim() === "") {
      flush();
      continue;
    }
    paragraph.push(line);
  }

  flush();
  return blocks;
}

type Span = { text: string; bold?: boolean; italic?: boolean; code?: boolean };

/** Inline emphasis and code. Unclosed markers stay literal, as they should. */
export function parseSpans(text: string): Span[] {
  const spans: Span[] = [];
  const pattern = /(`[^`]+`)|(\*\*[^*]+\*\*)|(__[^_]+__)|(\*[^*\s][^*]*\*)/g;
  let cursor = 0;

  for (const match of text.matchAll(pattern)) {
    const start = match.index;
    if (start > cursor) spans.push({ text: text.slice(cursor, start) });

    const token = match[0];
    if (token.startsWith("`")) {
      spans.push({ text: token.slice(1, -1), code: true });
    } else if (token.startsWith("**") || token.startsWith("__")) {
      spans.push({ text: token.slice(2, -2), bold: true });
    } else {
      spans.push({ text: token.slice(1, -1), italic: true });
    }
    cursor = start + token.length;
  }

  if (cursor < text.length) spans.push({ text: text.slice(cursor) });
  return spans;
}

function Inline({ text }: { text: string }): React.ReactElement {
  return (
    <Text>
      {parseSpans(text).map((span, index) => (
        <Text key={index} bold={span.bold ?? false} italic={span.italic ?? false} inverse={span.code ?? false}>
          {span.text}
        </Text>
      ))}
    </Text>
  );
}

export function Markdown({ children }: { children: string }): React.ReactElement | null {
  const blocks = parseBlocks(children);
  if (blocks.length === 0) return null;

  return (
    <Box flexDirection="column">
      {blocks.map((block, index) => {
        switch (block.kind) {
          case "heading":
            return (
              <Box key={index} marginTop={index === 0 ? 0 : 1}>
                <Text bold>
                  <Inline text={block.text} />
                </Text>
              </Box>
            );

          case "list":
            return (
              <Box key={index} paddingLeft={block.indent * 2}>
                <Text color={theme.muted}>{block.marker} </Text>
                <Inline text={block.text} />
              </Box>
            );

          case "quote":
            return (
              <Box key={index}>
                <Text color={theme.muted}>{"│ "}</Text>
                <Text color={theme.faint}>
                  <Inline text={block.text} />
                </Text>
              </Box>
            );

          case "code":
            return (
              <Box key={index} flexDirection="column" marginY={1} paddingLeft={1}>
                {block.language ? (
                  <Text color={theme.faint}>{block.language}</Text>
                ) : null}
                {block.lines.map((line, lineIndex) => (
                  <Text key={lineIndex}>
                    <Text color={theme.muted}>{"│ "}</Text>
                    {line}
                  </Text>
                ))}
              </Box>
            );

          case "paragraph":
            return (
              <Box key={index} marginTop={index === 0 ? 0 : 1}>
                <Inline text={block.text} />
              </Box>
            );
        }
      })}
    </Box>
  );
}
