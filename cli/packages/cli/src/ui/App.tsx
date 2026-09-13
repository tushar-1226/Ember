/**
 * The interactive session.
 *
 * Owns everything that changes: the transcript, the turn in flight, the queue
 * of approvals waiting on the user. The pieces it renders are all dumb — this
 * is the only file that knows the session exists.
 */

import { Box, Text, useApp, useInput, useStdout, Static } from "ink";
import React from "react";

import type { ApprovalRequest, ApprovalResponse, UsedMemory } from "@ember-ai/core";

import { runSlashCommand, SLASH_COMMANDS, type Recall } from "../commands/slash.js";
import { startSession, withProjectContext, NotSignedIn, type Session } from "../session.js";
import { DONE_DOT, LIVE_DOT, elapsed, theme } from "../theme.js";
import { Approval, type PendingApproval } from "./Approval.js";
import { Composer } from "./Composer.js";
import { Markdown } from "./Markdown.js";
import { TranscriptItem, describeTool, summarizeResult, type Item } from "./Transcript.js";

export type AppOptions = {
  cwd: string;
  model?: string | undefined;
  threadId?: string | undefined;
  /**
   * Answer as Ember stood on this day. Retrieval already excludes anything
   * learned later; the model is also told not to speak as if it knows the
   * present. See _parse_as_of and the as_of branch in agent/graph.py.
   */
  asOf?: string | undefined;
  /** A prompt to run immediately, as though the user had typed it. */
  initialPrompt?: string | undefined;
};

export function App({ options }: { options: AppOptions }): React.ReactElement {
  const { exit } = useApp();
  const { stdout } = useStdout();

  const [items, setItems] = React.useState<Item[]>([]);
  const [live, setLive] = React.useState<string | null>(null);
  const [busySince, setBusySince] = React.useState<number | null>(null);
  const [input, setInput] = React.useState("");
  const [history, setHistory] = React.useState<string[]>([]);
  const [pending, setPending] = React.useState<PendingApproval | null>(null);
  const [session, setSession] = React.useState<Session | null>(null);
  const [model, setModel] = React.useState(options.model ?? "");
  const [tokens, setTokens] = React.useState({ in: 0, out: 0 });
  const [fatal, setFatal] = React.useState<string | null>(null);
  const [, forceTick] = React.useState(0);

  const nextId = React.useRef(0);
  const lastMemories = React.useRef<UsedMemory[]>([]);
  const recall = React.useRef<Recall>({ loops: [], nudge: null });
  const [threadId, setThreadId] = React.useState(options.threadId ?? "");
  const approvalQueue = React.useRef<PendingApproval[]>([]);
  const sentFirst = React.useRef(false);
  const interruptedOnce = React.useRef(false);

  const push = React.useCallback((item: Omit<Item, "id">) => {
    setItems((current) => [...current, { ...item, id: nextId.current++ } as Item]);
  }, []);

  const notice = React.useCallback(
    (text: string, tone: "info" | "warn" = "info") => push({ kind: "notice", text, tone } as Omit<Item, "id">),
    [push],
  );

  // --- approvals ------------------------------------------------------------
  // Tool calls can arrive together, but a person can only answer one question
  // at a time, so they queue rather than overwrite each other.
  const drainQueue = React.useCallback(() => {
    setPending((current) => current ?? approvalQueue.current.shift() ?? null);
  }, []);

  const approve = React.useCallback(
    (request: ApprovalRequest): Promise<ApprovalResponse> =>
      new Promise<ApprovalResponse>((resolve) => {
        const entry: PendingApproval = {
          request,
          respond: (answer) => {
            resolve(answer);
            setPending(approvalQueue.current.shift() ?? null);
          },
        };
        approvalQueue.current.push(entry);
        drainQueue();
      }),
    [drainQueue],
  );

  // --- the elapsed counter --------------------------------------------------
  React.useEffect(() => {
    if (busySince === null) return;
    const timer = setInterval(() => forceTick((n) => n + 1), 1000);
    return () => clearInterval(timer);
  }, [busySince]);

  // --- session startup ------------------------------------------------------
  React.useEffect(() => {
    let cancelled = false;

    void (async () => {
      try {
        const started = await startSession({
          cwd: options.cwd,
          approve,
          ...(options.threadId ? { threadId: options.threadId } : {}),
          events: {
            text: (chunk) => setLive((current) => (current ?? "") + chunk),
            serverToolStart: (name) =>
              push({ kind: "tool", label: name, detail: "running", status: "ok" } as Omit<Item, "id">),
            toolCall: ({ name, input: toolInput }) =>
              push({
                kind: "tool",
                label: describeTool(name, toolInput),
                detail: "",
                status: "ok",
              } as Omit<Item, "id">),
            toolResult: ({ outcome }) => {
              // Replace the line we optimistically printed with its outcome,
              // so the transcript reads as a record rather than a plan.
              setItems((current) => {
                const index = current.findLastIndex((i) => i.kind === "tool" && i.detail === "");
                if (index === -1) return current;
                const summary =
                  "output" in outcome
                    ? summarizeResult(outcome.output)
                    : { detail: outcome.error, status: "declined" as const };
                const copy = [...current];
                copy[index] = { ...(copy[index] as Extract<Item, { kind: "tool" }>), ...summary };
                return copy;
              });
            },
            memory: (memories) => {
              lastMemories.current = memories;
              push({ kind: "memory", memories } as Omit<Item, "id">);
            },
            contractGap: (missing) =>
              notice(
                `This server expects tools this version doesn't have (${missing.join(", ")}). Update with: npm i -g @ember-ai/cli`,
                "warn",
              ),
            error: (message) => notice(message, "warn"),
            closed: ({ willRetry, reason }) => {
              if (willRetry) notice("Connection dropped; reconnecting…");
              else if (reason) notice(reason, "warn");
            },
          },
        });

        await started.connection.connect();
        if (cancelled) return;

        setSession(started);
        if (!model) setModel("default");

        notice(`${started.root}`);
        if (started.context) notice("Loaded EMBER.md");
        if (started.projectGrantsIgnored) {
          notice(
            "This project's .ember/settings.json asks for permissions. Run /trust to grant them.",
            "warn",
          );
        }

        setThreadId(started.threadId);

        const nudge = await started.api.pendingNudge();
        if (nudge && !cancelled) {
          recall.current.nudge = nudge;
          notice(nudge.content);
          notice("/nudge helpful · not-now · forget");
          // Showing it is delivery. Mark it set-aside now so it doesn't greet
          // the user again every session; /nudge can still say what it was worth.
          void started.api.reactToNudge(nudge.id, "not_now");
        }
      } catch (e) {
        if (!cancelled) setFatal(e instanceof NotSignedIn ? e.message : (e as Error).message);
      }
    })();

    return () => {
      cancelled = true;
    };
    // Runs once: the session is the thing this component is for.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // --- sending --------------------------------------------------------------
  const send = React.useCallback(
    async (text: string) => {
      if (!session) return;

      push({ kind: "user", text } as Omit<Item, "id">);
      setHistory((current) => [...current, text]);
      setBusySince(Date.now());
      setLive("");

      const message = sentFirst.current ? text : withProjectContext(text, session.context);
      sentFirst.current = true;

      const result = await session.connection.ask(message, {
        thread_id: threadId || session.threadId,
        ...(model && model !== "default" ? { model_key: model } : {}),
        ...(options.asOf ? { as_of: options.asOf } : {}),
      });

      setBusySince(null);
      setLive(null);
      if (result.text.trim()) push({ kind: "assistant", text: result.text } as Omit<Item, "id">);
      if (result.cancelled) notice("Interrupted.");
      if (result.error) notice(result.error, "warn");
      setTokens((current) => ({
        in: current.in + (result.tokensIn ?? 0),
        out: current.out + (result.tokensOut ?? 0),
      }));
    },
    [session, model, threadId, options.asOf, push, notice],
  );

  const submit = React.useCallback(
    (text: string) => {
      setInput("");
      if (!text.startsWith("/")) {
        void send(text);
        return;
      }

      const outcome = runSlashCommand(text, {
        session,
        model,
        tokens,
        memories: lastMemories.current,
        recall: recall.current,
        setModel,
        setThread: setThreadId,
        clear: () => setItems([]),
        exit,
      });
      if (outcome instanceof Promise) {
        void outcome.then((lines) => lines.forEach((line) => notice(line)));
      } else {
        outcome.forEach((line) => notice(line));
      }
    },
    [send, session, model, tokens, notice, exit],
  );

  // Run a prompt passed on the command line, once the session is up.
  React.useEffect(() => {
    if (session && options.initialPrompt && !sentFirst.current) void send(options.initialPrompt);
  }, [session, options.initialPrompt, send]);

  // A session that cannot start has nothing to be interactive about. Print the
  // reason and leave, rather than parking a full-screen app that only responds
  // to ctrl-c.
  React.useEffect(() => {
    if (fatal === null) return;
    const timer = setTimeout(exit, 0);
    return () => clearTimeout(timer);
  }, [fatal, exit]);

  // --- global keys ----------------------------------------------------------
  useInput((_input, key) => {
    if (key.escape && busySince !== null) {
      session?.connection.cancel();
      return;
    }
    if (key.ctrl && _input === "c") {
      if (busySince !== null && !interruptedOnce.current) {
        interruptedOnce.current = true;
        session?.connection.cancel();
        return;
      }
      session?.connection.close();
      exit();
    }
  });

  if (fatal) {
    return (
      <Box flexDirection="column" marginTop={1}>
        <Text>{fatal}</Text>
      </Box>
    );
  }

  const width = stdout?.columns ?? 80;
  const rootName = session ? session.root.split("/").filter(Boolean).pop() : "";

  return (
    <Box flexDirection="column">
      <Static items={items}>{(item) => <TranscriptItem key={item.id} item={item} />}</Static>

      {live !== null && live !== "" ? (
        <Box marginTop={1} flexDirection="column">
          <Markdown>{live}</Markdown>
        </Box>
      ) : null}

      {pending ? <Approval pending={pending} /> : null}

      <Box marginTop={1} flexDirection="column">
        <Box>
          <Text color={busySince !== null ? theme.live : theme.faint}>
            {busySince !== null ? LIVE_DOT : DONE_DOT}
          </Text>
          <Text color={theme.faint}>
            {busySince !== null
              ? ` thinking  ${elapsed(busySince)}  esc to interrupt`
              : session
                ? ` ${rootName}  ${model}${options.asOf ? `  as of ${options.asOf}` : ""}${tokens.in + tokens.out > 0 ? `  ${tokens.in + tokens.out} tokens` : ""}`
                : " connecting…"}
          </Text>
        </Box>

        {!pending ? (
          <Composer
            value={input}
            onChange={setInput}
            onSubmit={submit}
            history={history}
            disabled={session === null || busySince !== null}
            placeholder={
              width > 70
                ? `Ask Ember, or ${SLASH_COMMANDS.map((c) => c.name).slice(0, 3).join(" ")} …`
                : "Ask Ember…"
            }
          />
        ) : null}
      </Box>
    </Box>
  );
}
