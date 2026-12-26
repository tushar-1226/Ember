"use client";

import { use, useEffect, useRef, useState } from "react";
import Link from "next/link";
import { Sidebar } from "@/components/sidebar";
import { ProjectSidebar } from "@/components/project-sidebar";
import { ModelPicker } from "@/components/model-picker";
import { motion, AnimatePresence } from "framer-motion";
import {
  getChats,
  getProject,
  getChatHistory,
  streamChat,
  getModels,
  chooseModel,
  deleteChat,
  regenerateChat,
  rewindChatForEdit,
  type ChatSummary,
  type ProjectSummary,
  type ModelInfo,
  type ModelKey,
} from "@/lib/api";
import { ChatMessageItem, toChatMsgs, type ChatMsg } from "@/components/chat-message";
import { toast, toastError } from "@/components/feedback";
import { OFFLINE_MESSAGE, humanize } from "@/lib/errors";


export default function ProjectDetailView({ params }: { params: Promise<{ id: string }> }) {
  const unwrappedParams = use(params);
  const projectId = unwrappedParams.id;

  const [activeThreadId, setActiveThreadId] = useState<string | null>(null);
  const [value, setValue] = useState("");
  const [messages, setMessages] = useState<ChatMsg[]>([]);
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [project, setProject] = useState<ProjectSummary | null>(null);
  const [streaming, setStreaming] = useState(false);
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [model, setModel] = useState<ModelKey>("");
  const [isRecording, setIsRecording] = useState(false);
  const [chatToDelete, setChatToDelete] = useState<string | null>(null);
  const [webSearchEnabled, setWebSearchEnabled] = useState(true);
  const [tool, setTool] = useState<string | null>(null);
  const [editing, setEditing] = useState<{ index: number; text: string } | null>(null);
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const abortRef = useRef<AbortController | null>(null);
  // A chat started on this screen already has its messages here; loading its
  // (still empty) history would wipe the first reply as it streams in.
  const startedHere = useRef<string | null>(null);

  const toggleRecording = () => {
    const SpeechRecognition = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SpeechRecognition) {
      toast("Voice input doesn't work in this browser. Try Chrome or Edge.");
      return;
    }

    const recognition = new SpeechRecognition();
    recognition.continuous = false;
    recognition.interimResults = false;

    recognition.onstart = () => setIsRecording(true);
    recognition.onresult = (event: any) => {
      const transcript = event.results[0][0].transcript;
      setValue((prev) => prev + (prev ? " " : "") + transcript);
    };
    recognition.onerror = () => setIsRecording(false);
    recognition.onend = () => setIsRecording(false);

    recognition.start();
  };

  useEffect(() => {
    getChats(projectId).then(setChats).catch(() => setChats([]));
    getModels()
      .then((list) => {
        setModels(list);
        setModel((cur) => chooseModel(list, cur || localStorage.getItem("ember_default_model")));
      })
      .catch(() => setModels([]));
    getProject(projectId)
      .then(setProject)
      .catch((e) => toastError(e, "Couldn't open this project. Try again."));
  }, [projectId]);

  // Load a chat when it's opened: not after every reply, which would race a
  // stopped reply the server is still saving.
  useEffect(() => {
    if (!activeThreadId) {
      Promise.resolve().then(() => setMessages([]));
      return;
    }
    if (startedHere.current === activeThreadId) return;
    setEditing(null);
    getChatHistory(activeThreadId)
      .then((history) => setMessages(toChatMsgs(history)))
      .catch((e) => toastError(e, "Couldn't load this chat. Try again."));
  }, [activeThreadId]);

  // Esc stops a reply that's still coming.
  useEffect(() => {
    if (!streaming) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") abortRef.current?.abort();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [streaming]);

  function patchLast(patch: (m: ChatMsg) => ChatMsg) {
    setMessages((prev) => {
      const next = [...prev];
      next[next.length - 1] = patch(next[next.length - 1]);
      return next;
    });
  }

  /** Send one message and stream the reply into a new user/assistant pair. */
  async function runTurn(threadId: string, message: string, regenerate = false) {
    setActionError(null);
    setEditing(null);
    setMessages((prev) => [...prev, { role: "user", content: message }, { role: "assistant", content: "" }]);
    setStreaming(true);
    setTool(null);
    const controller = new AbortController();
    abortRef.current = controller;
    try {
      await streamChat(
        {
          message,
          thread_id: threadId,
          project_id: projectId,
          model_key: model,
          enable_web_search: webSearchEnabled,
          regenerate,
        },
        (e) => {
          if ("text" in e) {
            patchLast((m) => ({ ...m, content: m.content + e.text }));
          } else if ("tool_start" in e) {
            setTool(e.tool_start);
          } else if ("tool_end" in e) {
            setTool(null);
          } else if ("model_fallback" in e) {
            patchLast((m) => ({ ...m, fallback: e.model_fallback }));
            // Don't send the next message to the model that just failed.
            setModel(e.model_fallback.used);
          } else if ("memory_used" in e) {
            patchLast((m) => ({ ...m, usedMemories: e.memory_used }));
          } else if ("error" in e) {
            patchLast(() => ({
              role: "assistant",
              content: "The model couldn't answer. Pick a different model or try again in a moment.",
            }));
          }
        },
        controller.signal,
      );
    } catch (err) {
      if (controller.signal.aborted) {
        // Keep what arrived; the server saves the same text as a stopped reply.
        patchLast((m) => ({ ...m, stopped: true }));
      } else {
        patchLast(() => ({ role: "assistant", content: humanize(err, OFFLINE_MESSAGE) }));
      }
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setTool(null);
      getChats(projectId).then(setChats).catch(() => {});
    }
  }

  const handleSend = async () => {
    const msg = value.trim();
    if (!msg || streaming) return;
    setValue("");
    let threadId = activeThreadId;
    if (!threadId) {
      threadId = `c-${Math.random().toString(36).substring(2, 10)}`;
      startedHere.current = threadId;
      setMessages([]);
      setActiveThreadId(threadId);
    }
    await runTurn(threadId, msg);
  };

  function stop() {
    abortRef.current?.abort();
  }

  /** Ask the last message again, with whichever model is picked now. */
  async function regenerate() {
    if (streaming || !activeThreadId) return;
    const lastUser = messages.map((m) => m.role).lastIndexOf("user");
    if (lastUser < 0) return;
    setActionError(null);
    setStreaming(true); // nothing else may start while the server rewinds
    try {
      const { message } = await regenerateChat(activeThreadId);
      if (messages[lastUser].content !== message) {
        // This screen and the server disagree about the last message: show
        // what the server has, then ask that.
        setMessages(toChatMsgs(await getChatHistory(activeThreadId)));
      }
      setMessages((prev) => prev.slice(0, prev.map((m) => m.role).lastIndexOf("user")));
      await runTurn(activeThreadId, message, true);
    } catch {
      setStreaming(false);
      setActionError("Couldn't regenerate that reply. Try again in a moment.");
    }
  }

  /** Replace one of the user's messages and continue from it. */
  async function saveEdit() {
    if (!editing || streaming || !activeThreadId) return;
    const text = editing.text.trim();
    if (!text) return;
    const index = editing.index;
    const userIndex = messages.slice(0, index).filter((m) => m.role === "user").length;
    setActionError(null);
    setStreaming(true); // nothing else may start while the server rewinds
    try {
      await rewindChatForEdit(activeThreadId, userIndex);
      setMessages((prev) => prev.slice(0, index));
      await runTurn(activeThreadId, text);
    } catch {
      setStreaming(false);
      setActionError("Couldn't edit that message. Try again in a moment.");
    }
  }

  function copyMessage(i: number) {
    navigator.clipboard?.writeText(messages[i].content).then(() => {
      setCopiedIndex(i);
      setTimeout(() => setCopiedIndex((c) => (c === i ? null : c)), 1500);
    });
  }

  const renderComposer = (className = "") => (
    <div className={`relative rounded-3xl border border-border-soft bg-surface/50 p-2 shadow-lg backdrop-blur-xl transition-colors focus-within:border-white/20 ${className}`}>
      <textarea
        value={value}
        onChange={(e) => setValue(e.target.value)}
        onKeyDown={(e) => {
          if (e.key === "Enter" && !e.shiftKey) {
            e.preventDefault();
            handleSend();
          }
        }}
        rows={2}
        placeholder="Message Ember..."
        className="w-full resize-none bg-transparent px-4 py-3 text-[15px] leading-relaxed text-foreground placeholder:text-faint focus:outline-none"
      />
      <div className="flex items-center justify-between px-2 pb-2">
        <div className="flex gap-2">
          <button 
            className={`p-2 transition-colors rounded-full hover:bg-surface ${isRecording ? 'text-accent animate-pulse' : 'text-muted hover:text-foreground'}`}
            onClick={toggleRecording}
            title="Voice typing"
          >
            <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z"></path>
              <path d="M19 10v2a7 7 0 0 1-14 0v-2"></path>
              <line x1="12" y1="19" x2="12" y2="23"></line>
              <line x1="8" y1="23" x2="16" y2="23"></line>
            </svg>
          </button>
        </div>
        <div className="flex items-center gap-3">
          <button 
            type="button"
            onClick={() => setWebSearchEnabled(!webSearchEnabled)}
            className={`flex items-center justify-center p-2 rounded-full transition-colors ${webSearchEnabled ? 'text-ember-amber bg-ember-amber/10 hover:bg-ember-amber/20' : 'text-muted hover:text-foreground hover:bg-surface'}`}
            title={webSearchEnabled ? "Web Search enabled" : "Web Search disabled"}
          >
            <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
              <circle cx="12" cy="12" r="10"></circle>
              <line x1="2" y1="12" x2="22" y2="12"></line>
              <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path>
            </svg>
          </button>
          <ModelPicker
            models={models}
            value={model}
            onChange={setModel}
          />
          {streaming ? (
            <button
              type="button"
              onClick={stop}
              aria-label="Stop"
              title="Stop (Esc)"
              className="grid h-9 w-9 place-items-center rounded-full bg-foreground text-void transition-opacity hover:opacity-90"
            >
              <svg width="12" height="12" viewBox="0 0 24 24" aria-hidden>
                <rect x="5" y="5" width="14" height="14" rx="2" fill="currentColor" />
              </svg>
            </button>
          ) : (
            <button
              type="button"
              onClick={handleSend}
              disabled={!value.trim()}
              aria-label="Send"
              title="Send"
              className="grid h-9 w-9 place-items-center rounded-full bg-foreground text-void transition-opacity hover:opacity-90 disabled:opacity-30"
            >
              <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
                <path d="M12 19V5M5 12l7-7 7 7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </button>
          )}
        </div>
      </div>
    </div>
  );

  return (
    <div className="h-[100dvh] overflow-hidden bg-background">
      {/* Main App Sidebar */}
      <Sidebar chats={chats} />

      <div className="flex h-full w-full md:pl-64">
        {/* Project Content Area */}
        <main className="relative flex min-w-0 flex-1 flex-col">
          {/* Header */}
          <header className="flex shrink-0 items-center gap-4 px-6 py-4">
            <Link href="/projects" className="text-muted hover:text-foreground transition-colors">
              <svg width="20" height="20" viewBox="0 0 24 24" fill="none">
                <path d="M19 12H5M12 19l-7-7 7-7" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
              </svg>
            </Link>
            <div className="flex items-center gap-2 text-[13px] text-muted">
              <span>All projects</span>
              <span className="text-border-soft">/</span>
              <span className="text-foreground">{project?.title || "Loading..."}</span>
            </div>
            
            {activeThreadId && (
              <button 
                onClick={() => {
                  abortRef.current?.abort();
                  startedHere.current = null;
                  setActiveThreadId(null);
                }}
                className="ml-auto text-[13px] font-medium text-foreground bg-surface/80 hover:bg-surface border border-border-soft px-3 py-1.5 rounded-full transition-colors flex items-center gap-2"
              >
                <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
                  <path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" />
                </svg>
                New chat
              </button>
            )}
          </header>

          {!activeThreadId ? (
            // Landing Page View
            <div className="flex-1 overflow-y-auto px-6 py-12 flex flex-col items-center">
              <div className="w-full max-w-3xl flex flex-col justify-center min-h-[50vh]">
                <h2 className="text-5xl text-foreground font-display font-medium tracking-tight mb-12 text-left leading-tight">
                  {project?.title || "Loading..."}
                </h2>
                
                {renderComposer("mb-12 shadow-2xl")}

                {chats.length > 0 && (
                  <div className="w-full animate-in fade-in slide-in-from-bottom-4 duration-500">
                    <h3 className="text-[11px] font-medium text-faint uppercase tracking-wider mb-4 px-2">Recent chats in this project</h3>
                    <div className="space-y-1">
                      {chats.map(c => (
                        <div 
                          key={c.id} 
                          onClick={() => setActiveThreadId(c.id)} 
                          className="w-full text-left p-4 rounded-2xl hover:bg-surface/50 transition-colors border border-transparent hover:border-border-soft flex items-center justify-between group cursor-pointer"
                        >
                          <div className="flex items-center gap-3">
                            <div className="h-8 w-8 rounded-full bg-surface flex items-center justify-center text-muted group-hover:text-foreground transition-colors border border-border-soft">
                              <svg width="14" height="14" viewBox="0 0 24 24" fill="none">
                                <path d="M21 15a2 2 0 0 1-2 2H7l-4 4V5a2 2 0 0 1 2-2h14a2 2 0 0 1 2 2z" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round" />
                              </svg>
                            </div>
                            <span className="text-foreground text-[14px] font-medium">{c.title}</span>
                          </div>
                          <div className="flex items-center gap-4">
                            <span className="text-faint text-[12px] group-hover:text-muted transition-colors">
                              {new Date(c.updated_at).toLocaleDateString(undefined, { month: 'short', day: 'numeric' })}
                            </span>
                            <button
                              onClick={(e) => {
                                e.stopPropagation();
                                setChatToDelete(c.id);
                              }}
                              className="text-muted hover:text-foreground p-1.5 rounded-md hover:bg-raised transition-colors opacity-0 group-hover:opacity-100"
                              aria-label="Delete chat"
                            >
                              <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                                <path d="M3 6h18"></path>
                                <path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"></path>
                                <path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"></path>
                              </svg>
                            </button>
                          </div>
                        </div>
                      ))}
                    </div>
                  </div>
                )}
              </div>
            </div>
          ) : (
            // Active Chat View
            <div className="flex-1 flex flex-col min-h-0" data-lenis-prevent>
              <div className="flex-1 overflow-y-auto px-6 pt-6 pb-4 flex flex-col">
                <div className="mx-auto w-full max-w-3xl flex min-h-full flex-col">
                  <div className="space-y-6 mt-auto">
                    {messages.map((m, i) => (
                      <div key={i} className={`flex ${m.role === "user" ? "justify-end" : "justify-start"}`}>
                        <ChatMessageItem
                          m={m}
                          isLast={i === messages.length - 1}
                          streaming={streaming}
                          canRewind={!streaming}
                          tool={tool}
                          copied={copiedIndex === i}
                          editText={editing?.index === i ? editing.text : null}
                          onEditChange={(text) => setEditing({ index: i, text })}
                          onSaveEdit={saveEdit}
                          onCancelEdit={() => setEditing(null)}
                          onStartEdit={() => setEditing({ index: i, text: m.content })}
                          onCopy={() => copyMessage(i)}
                          onRegenerate={regenerate}
                        />
                      </div>
                    ))}
                  </div>
                </div>
              </div>
              <div className="shrink-0 px-6 pb-6 pt-2">
                <div className="mx-auto w-full max-w-3xl">
                  {actionError && (
                    <p role="alert" className="mb-2 text-center text-[12px] text-muted">
                      {actionError}
                    </p>
                  )}
                  {renderComposer()}
                </div>
              </div>
            </div>
          )}
        </main>

        {/* Project Knowledge Sidebar */}
        <div className="hidden xl:flex h-full flex-col justify-start pr-6 py-6 overflow-y-auto">
          {project && <ProjectSidebar project={project} />}
        </div>
      </div>

      <AnimatePresence>
        {chatToDelete && (
          <motion.div
            initial={{ opacity: 0 }}
            animate={{ opacity: 1 }}
            exit={{ opacity: 0 }}
            className="fixed inset-0 z-[100] flex items-center justify-center bg-black/60 backdrop-blur-sm px-4"
            onClick={() => setChatToDelete(null)}
          >
            <motion.div
              initial={{ opacity: 0, scale: 0.95, y: 10 }}
              animate={{ opacity: 1, scale: 1, y: 0 }}
              exit={{ opacity: 0, scale: 0.95, y: 10 }}
              className="w-full max-w-sm rounded-2xl border border-ember-amber/20 bg-surface shadow-2xl overflow-hidden"
              onClick={e => e.stopPropagation()}
            >
              <div className="p-6">
                <div className="flex items-center gap-3 mb-4">
                  <div className="h-10 w-10 rounded-full bg-ember-amber/10 flex items-center justify-center text-ember-amber">
                    <svg width="20" height="20" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M3 6h18"></path>
                      <path d="M19 6v14c0 1-1 2-2 2H7c-1 0-2-1-2-2V6"></path>
                      <path d="M8 6V4c0-1 1-2 2-2h4c1 0 2 1 2 2v2"></path>
                    </svg>
                  </div>
                  <h3 className="text-lg font-medium text-foreground">Delete Chat</h3>
                </div>
                <p className="text-muted text-[13px] leading-relaxed mb-6">
                  Are you sure you want to permanently delete this chat? This action cannot be undone.
                </p>
                <div className="flex justify-end gap-3">
                  <button
                    onClick={() => setChatToDelete(null)}
                    className="px-4 py-2 rounded-xl text-sm font-medium text-foreground bg-surface hover:bg-surface/80 border border-border-soft transition-colors"
                  >
                    Cancel
                  </button>
                  <button
                    onClick={async () => {
                      try {
                        await deleteChat(chatToDelete);
                        setChats(chats.filter(chat => chat.id !== chatToDelete));
                        setChatToDelete(null);
                      } catch (err) {
                        toastError(err, "Couldn't delete that chat. Try again.");
                      }
                    }}
                    className="px-4 py-2 rounded-xl text-sm font-medium text-void bg-ember-amber hover:bg-ember-gold transition-colors"
                  >
                    Delete Chat
                  </button>
                </div>
              </div>
            </motion.div>
          </motion.div>
        )}
      </AnimatePresence>
    </div>
  );
}
