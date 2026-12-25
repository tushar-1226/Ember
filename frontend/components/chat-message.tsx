"use client";

/**
 * One message in a chat, shared by Chats (/reflect) and project chats: the
 * bubble, the inline editor for a user message, and the actions under it
 * (copy a reply, regenerate the last one, edit a message of the user's).
 */

import type { ChatMessage, ModelFallback, UsedMemory } from "@/lib/api";
import { MemoryCitation } from "@/components/memory-citation";
import { MessageContent } from "@/components/message-content";

export type ChatMsg = {
  role: "user" | "assistant";
  content: string;
  usedMemories?: UsedMemory[];
  fallback?: ModelFallback;
  /** The user stopped this reply partway. */
  stopped?: boolean;
};

/** "Attached: report.pdf" is shown with a message but isn't part of what was asked. */
export const ATTACHED_NOTE = /\n\nAttached: [^\n]*$/;

export function toChatMsgs(history: ChatMessage[]): ChatMsg[] {
  return history
    .filter((m) => m.role === "user" || m.role === "assistant")
    .map((m) => ({
      role: m.role as "user" | "assistant",
      content: m.content,
      usedMemories: m.used_memories ?? undefined,
      stopped: m.status === "stopped",
    }));
}

/** A small icon button under a message (copy, regenerate, edit). */
export function MsgAction({ label, onClick, children }: { label: string; onClick: () => void; children: React.ReactNode }) {
  return (
    <button
      type="button"
      onClick={onClick}
      title={label}
      aria-label={label}
      className="grid h-7 w-7 place-items-center rounded-md text-faint transition-colors hover:bg-surface hover:text-foreground"
    >
      <svg
        width="14"
        height="14"
        viewBox="0 0 24 24"
        fill="none"
        stroke="currentColor"
        strokeWidth="1.8"
        strokeLinecap="round"
        strokeLinejoin="round"
        aria-hidden
      >
        {children}
      </svg>
    </button>
  );
}

export function ChatMessageItem({
  m,
  isLast,
  streaming,
  canRewind,
  tool,
  copied,
  editText,
  onEditChange,
  onSaveEdit,
  onCancelEdit,
  onStartEdit,
  onCopy,
  onRegenerate,
}: {
  m: ChatMsg;
  isLast: boolean;
  /** A reply is coming in (this one, if it's the last). */
  streaming: boolean;
  /** Regenerate and Edit are allowed (not while streaming, not in a temporary chat). */
  canRewind: boolean;
  tool?: string | null;
  copied: boolean;
  /** The editor's text, when this message is being edited. */
  editText: string | null;
  onEditChange: (text: string) => void;
  onSaveEdit: () => void;
  onCancelEdit: () => void;
  onStartEdit: () => void;
  onCopy: () => void;
  onRegenerate: () => void;
}) {
  const isEditing = editText !== null;
  return (
    <div
      className={`group flex max-w-[85%] flex-col ${m.role === "user" ? "items-end" : "items-start"} ${isEditing ? "w-full" : ""}`}
    >
      {isEditing ? (
        <div className="w-full rounded-2xl border border-border-soft bg-surface/80 p-2">
          <textarea
            autoFocus
            value={editText}
            onChange={(e) => onEditChange(e.target.value)}
            onKeyDown={(e) => {
              if (e.key === "Enter" && !e.shiftKey) {
                e.preventDefault();
                onSaveEdit();
              } else if (e.key === "Escape") {
                onCancelEdit();
              }
            }}
            rows={Math.min(8, Math.max(2, editText.split("\n").length))}
            aria-label="Edit message"
            className="w-full resize-none bg-transparent px-2 py-1.5 text-[15px] leading-relaxed text-foreground focus:outline-none"
          />
          <div className="flex items-center justify-between gap-2 px-1 pb-0.5">
            <span className="font-mono text-[11px] text-faint">replies after this message are replaced</span>
            <div className="flex gap-2">
              <button
                type="button"
                onClick={onCancelEdit}
                className="rounded-full px-3 py-1 text-[13px] text-muted transition-colors hover:text-foreground"
              >
                Cancel
              </button>
              <button
                type="button"
                onClick={onSaveEdit}
                disabled={!editText.trim()}
                className="rounded-full bg-foreground px-3 py-1 text-[13px] font-medium text-void disabled:opacity-30"
              >
                Send
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div
          className={
            m.role === "user"
              ? "max-w-full whitespace-pre-wrap rounded-2xl rounded-br-md bg-foreground px-4 py-2.5 text-[15px] text-void"
              : "max-w-full overflow-hidden rounded-2xl rounded-bl-md border border-border-soft bg-surface/80 px-4 py-2.5 text-[15px] leading-relaxed text-foreground backdrop-blur"
          }
        >
          {m.content ? (
            m.role === "assistant" ? (
              <>
                <MessageContent content={m.content} />
                {m.stopped && <p className="mt-2 font-mono text-[11px] text-faint">Stopped</p>}
                {m.fallback && (
                  <p className="mt-2 font-mono text-[11px] text-faint">
                    {m.fallback.requested_label} didn&apos;t answer, so {m.fallback.used_label} replied.
                  </p>
                )}
                {m.usedMemories && m.usedMemories.length > 0 && <MemoryCitation memories={m.usedMemories} />}
              </>
            ) : (
              m.content
            )
          ) : m.stopped ? (
            <span className="font-mono text-[12px] text-faint">Stopped before replying.</span>
          ) : streaming && isLast ? (
            <span className="inline-flex items-center gap-1 text-muted">
              <span className="h-1.5 w-1.5 animate-flicker rounded-full bg-ember-amber" />
              {tool ? `using ${tool}…` : "thinking…"}
            </span>
          ) : null}
        </div>
      )}

      {/* Shown on hover, and always under the last reply. */}
      {!isEditing && !(streaming && isLast) && (
        <div
          className={`mt-1 flex items-center gap-0.5 transition-opacity focus-within:opacity-100 group-hover:opacity-100 ${
            isLast && m.role === "assistant" ? "opacity-100" : "opacity-0"
          }`}
        >
          {m.role === "assistant" && m.content && (
            <MsgAction label={copied ? "Copied" : "Copy"} onClick={onCopy}>
              {copied ? (
                <path d="M5 12l5 5L20 7" />
              ) : (
                <>
                  <rect x="9" y="9" width="11" height="11" rx="2" />
                  <path d="M5 15V5a2 2 0 0 1 2-2h10" />
                </>
              )}
            </MsgAction>
          )}
          {m.role === "assistant" && isLast && canRewind && (
            <MsgAction label="Regenerate" onClick={onRegenerate}>
              <path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7" />
            </MsgAction>
          )}
          {m.role === "user" && canRewind && (
            <MsgAction label="Edit" onClick={onStartEdit}>
              <path d="M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4" />
            </MsgAction>
          )}
        </div>
      )}
    </div>
  );
}
