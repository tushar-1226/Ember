/**
 * The prompt line.
 *
 * Hand-rolled rather than pulled from a package: what's needed is one line of
 * text, a cursor, and history recall, and owning those is cheaper than owning
 * a dependency that also wants to own key handling.
 */

import { Box, Text, useInput } from "ink";
import React from "react";

import { theme } from "../theme.js";

export function Composer({
  value,
  onChange,
  onSubmit,
  history,
  disabled,
  placeholder,
}: {
  value: string;
  onChange(next: string): void;
  onSubmit(text: string): void;
  history: string[];
  disabled: boolean;
  placeholder: string;
}): React.ReactElement {
  const [cursor, setCursor] = React.useState(value.length);
  // -1 means "composing something new"; anything else indexes back through
  // history, newest first.
  const [recall, setRecall] = React.useState(-1);

  React.useEffect(() => {
    setCursor((current) => Math.min(current, value.length));
  }, [value]);

  useInput(
    (input, key) => {
      if (key.return) {
        const text = value.trim();
        if (text === "") return;
        onSubmit(text);
        setCursor(0);
        setRecall(-1);
        return;
      }

      if (key.upArrow || key.downArrow) {
        const next = key.upArrow ? recall + 1 : recall - 1;
        if (next < -1 || next >= history.length) return;
        setRecall(next);
        const recalled = next === -1 ? "" : history[history.length - 1 - next] ?? "";
        onChange(recalled);
        setCursor(recalled.length);
        return;
      }

      if (key.leftArrow) {
        setCursor((c) => Math.max(0, c - 1));
        return;
      }
      if (key.rightArrow) {
        setCursor((c) => Math.min(value.length, c + 1));
        return;
      }

      if (key.backspace || key.delete) {
        if (cursor === 0) return;
        onChange(value.slice(0, cursor - 1) + value.slice(cursor));
        setCursor((c) => c - 1);
        return;
      }

      // Ignore control sequences that aren't handled above, rather than
      // pasting their escape codes into the prompt.
      if (key.ctrl || key.meta || key.escape || key.tab) return;
      if (input === "") return;

      onChange(value.slice(0, cursor) + input + value.slice(cursor));
      setCursor((c) => c + input.length);
    },
    { isActive: !disabled },
  );

  const showPlaceholder = value === "" && !disabled;
  const before = value.slice(0, cursor);
  const under = value.slice(cursor, cursor + 1) || " ";
  const after = value.slice(cursor + 1);

  return (
    <Box>
      <Text color={disabled ? theme.faint : theme.muted}>{"› "}</Text>
      {showPlaceholder ? (
        <Text color={theme.faint}>{placeholder}</Text>
      ) : (
        <Text>
          {before}
          <Text inverse={!disabled}>{under}</Text>
          {after}
        </Text>
      )}
    </Box>
  );
}
