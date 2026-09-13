/**
 * The connection to Ember.
 *
 * Everything a caller needs to run a turn: connect, authenticate, stream the
 * reply, and — the part that makes this different from an HTTP client — answer
 * the server's tool calls by running them here and sending the results back.
 *
 * Tool execution deliberately does not block frame handling. The server can ask
 * for more than one tool at a time, and a caller waiting on an approval prompt
 * must not stop the rest of the turn from streaming.
 */

import {
  CLOSE_PROTOCOL_MISMATCH,
  CLOSE_UNAUTHORIZED,
  PROTOCOL_VERSION,
  isToolName,
  type DoneFrame,
  type ReadyFrame,
  type ServerFrame,
  type UsedMemory,
  type UserMessageFrame,
} from "./protocol.js";
import type { ToolExecutor, ToolOutcome } from "./tools/index.js";

export type AgentEvents = {
  ready?(frame: ReadyFrame): void;
  /** A chunk of the assistant's reply, as it arrives. */
  text?(chunk: string): void;
  /** A tool the *server* ran (web search, image generation). Display only. */
  serverToolStart?(name: string, input: unknown): void;
  serverToolEnd?(name: string): void;
  /** A tool this client is about to run. */
  toolCall?(call: { id: string; name: string; input: Record<string, unknown> }): void;
  toolResult?(result: { id: string; name: string; outcome: ToolOutcome }): void;
  memory?(memories: UsedMemory[]): void;
  /**
   * The server expects tools this client does not implement. Not fatal — the
   * turn still runs — but every call to a missing tool comes back as an error,
   * so the user deserves to know their client is out of date.
   */
  contractGap?(missing: string[]): void;
  error?(message: string): void;
  closed?(info: { code: number; reason: string; willRetry: boolean }): void;
};

export type TurnResult = {
  text: string;
  // Explicitly `| undefined` because exactOptionalPropertyTypes distinguishes
  // "absent" from "present and undefined", and these are built by spreading.
  tokensIn?: number | undefined;
  tokensOut?: number | undefined;
  cancelled: boolean;
  error?: string | undefined;
};

export type ConnectionOptions = {
  apiUrl: string;
  apiKey: string;
  executor: ToolExecutor;
  events?: AgentEvents;
  /** Attempts before giving up on a dropped connection. Zero disables retry. */
  maxRetries?: number;
  /**
   * How to open the socket. Defaults to the global WebSocket; a seam so the
   * frame handling can be tested without standing up a real server, which is
   * the half of this file most likely to be quietly wrong.
   */
  createSocket?: (url: string) => WebSocket;
};

export class ConnectionError extends Error {}

/** WebSocket.OPEN, named once so a stand-in socket need not carry the statics. */
const OPEN = 1;

function websocketUrl(apiUrl: string): string {
  return `${apiUrl.replace(/^http/, "ws").replace(/\/+$/, "")}/agent/ws`;
}

export class AgentConnection {
  private socket: WebSocket | null = null;
  private ready: ReadyFrame | null = null;
  private events: AgentEvents;
  private turn: {
    resolve(result: TurnResult): void;
    text: string;
    abort: AbortController;
  } | null = null;
  private closedOnPurpose = false;
  private retries = 0;

  constructor(private readonly options: ConnectionOptions) {
    this.events = options.events ?? {};
  }

  get manifest(): ReadyFrame | null {
    return this.ready;
  }

  connect(): Promise<ReadyFrame> {
    this.closedOnPurpose = false;

    return new Promise((resolve, reject) => {
      let socket: WebSocket;
      try {
        const open = this.options.createSocket ?? ((url: string) => new WebSocket(url));
        socket = open(websocketUrl(this.options.apiUrl));
      } catch (e) {
        reject(new ConnectionError((e as Error).message));
        return;
      }
      this.socket = socket;
      let settled = false;

      socket.onopen = () => {
        socket.send(
          JSON.stringify({ type: "auth", token: this.options.apiKey, protocol: PROTOCOL_VERSION }),
        );
      };

      socket.onmessage = (event) => {
        let frame: ServerFrame;
        try {
          frame = JSON.parse(String(event.data)) as ServerFrame;
        } catch {
          return; // Unparseable frame: nothing useful to do but ignore it.
        }
        if (frame.type === "ready" && !settled) {
          settled = true;
          this.ready = frame;
          this.retries = 0;
          const missing = frame.tools.map((t) => t.name).filter((name) => !isToolName(name));
          if (missing.length > 0) this.events.contractGap?.(missing);
          this.events.ready?.(frame);
          resolve(frame);
          return;
        }
        void this.handle(frame);
      };

      socket.onerror = () => {
        if (!settled) {
          settled = true;
          reject(new ConnectionError(`Couldn't connect to Ember at ${this.options.apiUrl}.`));
        }
      };

      socket.onclose = (event) => {
        this.socket = null;
        // A 4xxx close is the server making a decision, not a network blip.
        // Retrying a rejected credential just fails again, more slowly.
        const isDecision =
          event.code === CLOSE_UNAUTHORIZED || event.code === CLOSE_PROTOCOL_MISMATCH;

        if (!settled) {
          settled = true;
          reject(new ConnectionError(this.describeClose(event.code, event.reason)));
          return;
        }

        this.finishTurn({ error: this.describeClose(event.code, event.reason) });

        const willRetry =
          !this.closedOnPurpose && !isDecision && this.retries < (this.options.maxRetries ?? 3);
        this.events.closed?.({ code: event.code, reason: event.reason, willRetry });
        if (willRetry) void this.retry();
      };
    });
  }

  private describeClose(code: number, reason: string): string {
    if (code === CLOSE_UNAUTHORIZED) return "Not signed in. Run `ember login`.";
    if (code === CLOSE_PROTOCOL_MISMATCH) {
      return reason || "This version of Ember is too old for the server. Update it.";
    }
    return reason || "The connection to Ember closed.";
  }

  private async retry(): Promise<void> {
    this.retries++;
    // Back off, but not so far that a blip costs the user a long wait.
    const delay = Math.min(1000 * 2 ** (this.retries - 1), 8000);
    await new Promise((resolve) => setTimeout(resolve, delay));
    if (this.closedOnPurpose) return;
    try {
      await this.connect();
    } catch (e) {
      this.events.error?.((e as Error).message);
    }
  }

  private send(frame: unknown): void {
    if (this.socket?.readyState !== OPEN) return;
    this.socket.send(JSON.stringify(frame));
  }

  private async handle(frame: ServerFrame): Promise<void> {
    switch (frame.type) {
      case "text":
        if (this.turn) this.turn.text += frame.text;
        this.events.text?.(frame.text);
        return;

      case "tool_start":
        this.events.serverToolStart?.(frame.name, frame.input);
        return;

      case "tool_end":
        this.events.serverToolEnd?.(frame.name);
        return;

      case "tool_call":
        await this.runTool(frame.id, frame.name, frame.input);
        return;

      case "memory_used":
        this.events.memory?.(frame.memories);
        return;

      case "done":
        this.finishTurn({ tokensIn: frame.tokens_in, tokensOut: frame.tokens_out });
        return;

      case "cancelled":
        this.finishTurn({ cancelled: true });
        return;

      case "error":
        this.events.error?.(frame.message);
        // An error frame is followed by done, which is what ends the turn —
        // except when the server gave up before starting one.
        if (this.turn) this.turn.text ||= "";
        return;

      case "pong":
      case "ready":
        return;
    }
  }

  private async runTool(id: string, name: string, input: Record<string, unknown>): Promise<void> {
    this.events.toolCall?.({ id, name, input });

    let outcome: ToolOutcome;
    try {
      outcome = await this.options.executor.execute(name, input, this.turn?.abort.signal);
    } catch (e) {
      // The executor is supposed to convert its own failures into outcomes.
      // If one escapes, the server is still waiting — answer it anyway.
      outcome = { error: (e as Error).message };
    }

    this.events.toolResult?.({ id, name, outcome });
    this.send({ type: "tool_result", id, ...outcome });
  }

  private finishTurn(partial: Partial<TurnResult>): void {
    const turn = this.turn;
    if (!turn) return;
    this.turn = null;
    turn.resolve({
      text: turn.text,
      cancelled: false,
      ...partial,
    });
  }

  /** Run one turn. Resolves when the server is done, cancelled, or gone. */
  ask(message: string, options: Omit<UserMessageFrame, "type" | "message"> = {}): Promise<TurnResult> {
    if (this.turn) {
      return Promise.reject(new ConnectionError("A turn is already running."));
    }
    if (this.socket?.readyState !== OPEN) {
      return Promise.reject(new ConnectionError("Not connected."));
    }

    return new Promise<TurnResult>((resolve) => {
      this.turn = { resolve, text: "", abort: new AbortController() };
      this.send({ type: "user_message", message, ...options });
    });
  }

  /** Interrupt the running turn. Aborts any tool mid-flight as well. */
  cancel(): void {
    this.turn?.abort.abort();
    this.send({ type: "cancel" });
  }

  close(): void {
    this.closedOnPurpose = true;
    this.turn?.abort.abort();
    this.finishTurn({ cancelled: true });
    this.socket?.close();
    this.socket = null;
  }
}

export type { DoneFrame };
