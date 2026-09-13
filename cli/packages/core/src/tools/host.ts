/**
 * Where file contents actually come from and go to.
 *
 * In a terminal the answer is the disk, and node:fs is the whole story. Inside
 * an editor it isn't: a file open with unsaved changes has contents the disk
 * doesn't know about, and a write that goes straight to disk behind the
 * editor's back loses the buffer, breaks undo, and produces a "file changed on
 * disk" conflict the user has to resolve by hand.
 *
 * So reads and writes go through a host the embedder supplies. The terminal
 * uses nodeFileHost; the VS Code extension supplies one backed by the editor's
 * own document and edit APIs, so an agent edit lands in the same undo stack as
 * one the user typed.
 *
 * Search deliberately does not go through here. grep and glob walk thousands of
 * files and want the disk; a few seconds of staleness in an unsaved buffer is a
 * fair trade for a search that finishes.
 */

import * as fs from "node:fs/promises";
import * as path from "node:path";

export type FileHost = {
  /** Raw bytes, so callers can decide what is and isn't text. */
  read(absolutePath: string): Promise<Buffer>;
  /** Create or replace a file, making parent directories as needed. */
  write(absolutePath: string, content: string): Promise<void>;
};

export const nodeFileHost: FileHost = {
  read: (absolutePath) => fs.readFile(absolutePath),
  write: async (absolutePath, content) => {
    await fs.mkdir(path.dirname(absolutePath), { recursive: true });
    await fs.writeFile(absolutePath, content, "utf8");
  },
};
