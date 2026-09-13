/**
 * The approval prompt.
 *
 * This is the control that replaces the server's sandbox, so it has to earn
 * its interruption: it shows the actual diff for an edit and the actual command
 * for a shell call. A prompt that only says "write to src/app.ts?" trains people
 * to press y, which is worse than having no gate at all.
 */

import { Box, Text, useInput } from "ink";
import React from "react";

import type { ApprovalRequest, ApprovalResponse } from "@ember-ai/core";

import { diffLines } from "../diff.js";
import { theme } from "../theme.js";

export type PendingApproval = {
  request: ApprovalRequest;
  respond(answer: ApprovalResponse): void;
};

function DiffView({ before, after }: { before: string; after: string }): React.ReactElement {
  const diff = diffLines(before, after);

  return (
    <Box flexDirection="column" marginTop={1}>
      {diff.lines.map((line, index) => {
        const gutter =
          line.kind === "added" ? "+" : line.kind === "removed" ? "-" : " ";
        const number = line.kind === "removed" ? line.oldNumber : line.newNumber;
        const color =
          line.kind === "added" ? theme.added : line.kind === "removed" ? theme.removed : theme.faint;
        return (
          <Text key={index} color={color}>
            {`  ${String(number ?? "").padStart(4, " ")} ${gutter} ${line.text}`}
          </Text>
        );
      })}
      {diff.elided > 0 ? (
        <Text color={theme.faint}>{`  … ${diff.elided} more changed line(s) not shown`}</Text>
      ) : null}
      <Box marginTop={1}>
        <Text color={theme.faint}>{`  +${diff.added} -${diff.removed}`}</Text>
      </Box>
    </Box>
  );
}

export function Approval({ pending }: { pending: PendingApproval }): React.ReactElement {
  const { request, respond } = pending;

  useInput((input, key) => {
    const choice = input.toLowerCase();
    if (choice === "y") respond("once");
    else if (choice === "a") respond("session");
    else if (choice === "n" || key.escape) respond("deny");
  });

  const isCommand = request.tool === "run_command";

  return (
    <Box flexDirection="column" marginTop={1} borderStyle="round" borderColor={theme.muted} paddingX={1}>
      <Text>
        <Text bold>{request.tool}</Text>
        <Text color={theme.faint}>{`  ${request.reason}`}</Text>
      </Text>

      {isCommand ? (
        <Box marginTop={1}>
          <Text color={theme.muted}>{"$ "}</Text>
          <Text>{request.subject}</Text>
        </Box>
      ) : (
        <Box marginTop={1}>
          <Text color={theme.faint}>{request.subject}</Text>
        </Box>
      )}

      {request.preview ? (
        <DiffView before={request.preview.before} after={request.preview.after} />
      ) : null}

      <Box marginTop={1}>
        <Text color={theme.faint}>
          {"y  run it    a  allow for this session    n  decline"}
        </Text>
      </Box>
    </Box>
  );
}
