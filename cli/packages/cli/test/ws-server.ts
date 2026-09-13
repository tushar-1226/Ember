/**
 * A minimal WebSocket server that speaks Ember's /agent/ws protocol.
 *
 * Written by hand rather than pulled in as a dependency because it exists for
 * exactly one purpose: to let the end-to-end test drive the real CLI binary
 * through a real socket, with a scripted server on the other end. The Python
 * backend needs Postgres and a live model; this needs neither, and still
 * exercises the handshake, the frame format, and the tool round trip.
 *
 * It implements only what that requires: text frames, no fragmentation, no
 * extensions, no compression.
 */

import { createHash } from "node:crypto";
import { createServer, type Server } from "node:http";
import type { Duplex } from "node:stream";

const WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11";

function encodeFrame(payload: string): Buffer {
  const body = Buffer.from(payload, "utf8");
  const length = body.length;

  let header: Buffer;
  if (length < 126) {
    header = Buffer.from([0x81, length]);
  } else if (length < 65536) {
    header = Buffer.alloc(4);
    header[0] = 0x81;
    header[1] = 126;
    header.writeUInt16BE(length, 2);
  } else {
    header = Buffer.alloc(10);
    header[0] = 0x81;
    header[1] = 127;
    header.writeBigUInt64BE(BigInt(length), 2);
  }
  return Buffer.concat([header, body]);
}

const OPCODE_TEXT = 0x1;
const OPCODE_CLOSE = 0x8;

/**
 * Pulls whole frames out of a stream that arrives in arbitrary chunks.
 *
 * Only text frames carry messages, but they are not the only frames that
 * arrive: a client that disconnects cleanly sends a close frame first, and
 * treating that as JSON is how this crashed the first time.
 */
function createDecoder(
  onMessage: (text: string) => void,
  onClose: () => void,
): (chunk: Buffer) => void {
  let buffer = Buffer.alloc(0);

  return (chunk: Buffer) => {
    buffer = Buffer.concat([buffer, chunk]);

    for (;;) {
      if (buffer.length < 2) return;

      const opcode = buffer[0]! & 0x0f;
      const masked = (buffer[1]! & 0x80) !== 0;
      let length = buffer[1]! & 0x7f;
      let offset = 2;

      if (length === 126) {
        if (buffer.length < 4) return;
        length = buffer.readUInt16BE(2);
        offset = 4;
      } else if (length === 127) {
        if (buffer.length < 10) return;
        length = Number(buffer.readBigUInt64BE(2));
        offset = 10;
      }

      let mask: Buffer | null = null;
      if (masked) {
        if (buffer.length < offset + 4) return;
        mask = buffer.subarray(offset, offset + 4);
        offset += 4;
      }

      if (buffer.length < offset + length) return;

      const payload = Buffer.from(buffer.subarray(offset, offset + length));
      if (mask) {
        // Every client-to-server frame is masked; unmask in place.
        for (let i = 0; i < payload.length; i++) payload[i] = payload[i]! ^ mask[i % 4]!;
      }
      buffer = buffer.subarray(offset + length);

      if (opcode === OPCODE_CLOSE) {
        onClose();
        return;
      }
      // Ping and pong carry no message; nothing here needs to answer them.
      if (opcode === OPCODE_TEXT) onMessage(payload.toString("utf8"));
    }
  };
}

export type Peer = {
  send(frame: unknown): void;
  close(code?: number, reason?: string): void;
};

export type StubServer = {
  url: string;
  /** Every frame the CLI has sent, in order. */
  received: Record<string, unknown>[];
  stop(): Promise<void>;
};

/**
 * Start a server that runs `script` for each connection. The script is handed
 * the peer and a promise-returning wait for the next frame of a given type,
 * which is what makes a test read like the conversation it's checking.
 */
export async function startStubServer(
  script: (peer: Peer, next: (type: string) => Promise<Record<string, unknown>>) => Promise<void>,
): Promise<StubServer> {
  const received: Record<string, unknown>[] = [];
  const http: Server = createServer();

  http.on("upgrade", (request, socket: Duplex, head: Buffer) => {
    const key = request.headers["sec-websocket-key"];
    const accept = createHash("sha1").update(`${key}${WS_GUID}`).digest("base64");

    socket.write(
      "HTTP/1.1 101 Switching Protocols\r\n" +
        "Upgrade: websocket\r\n" +
        "Connection: Upgrade\r\n" +
        `Sec-WebSocket-Accept: ${accept}\r\n\r\n`,
    );

    const waiters: { type: string; resolve(frame: Record<string, unknown>): void }[] = [];
    const inbox: Record<string, unknown>[] = [];

    const deliver = (frame: Record<string, unknown>) => {
      const index = waiters.findIndex((w) => w.type === frame.type);
      if (index === -1) {
        inbox.push(frame);
        return;
      }
      waiters.splice(index, 1)[0]!.resolve(frame);
    };

    const decode = createDecoder(
      (text) => {
        const frame = JSON.parse(text) as Record<string, unknown>;
        received.push(frame);
        deliver(frame);
      },
      () => socket.end(),
    );

    socket.on("data", decode);
    socket.on("error", () => {});
    if (head.length > 0) decode(head);

    const peer: Peer = {
      send: (frame) => socket.write(encodeFrame(JSON.stringify(frame))),
      close: () => socket.end(),
    };

    const next = (type: string): Promise<Record<string, unknown>> => {
      const index = inbox.findIndex((f) => f.type === type);
      if (index !== -1) return Promise.resolve(inbox.splice(index, 1)[0]!);
      return new Promise((resolve) => waiters.push({ type, resolve }));
    };

    void script(peer, next).catch(() => {});
  });

  await new Promise<void>((resolve) => http.listen(0, "127.0.0.1", resolve));
  const address = http.address();
  const port = typeof address === "object" && address ? address.port : 0;

  return {
    url: `http://127.0.0.1:${port}`,
    received,
    stop: () =>
      new Promise<void>((resolve) => {
        http.closeAllConnections?.();
        http.close(() => resolve());
      }),
  };
}
