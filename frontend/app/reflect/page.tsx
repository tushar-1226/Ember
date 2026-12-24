"use client";

import { useEffect, useRef, useState } from "react";
import { motion, AnimatePresence } from "framer-motion";
import { ModelPicker } from "@/components/model-picker";
import { Sidebar } from "@/components/sidebar";
import { CustomizePanel } from "@/components/customize-panel";
import { MessageContent } from "@/components/message-content";
import { MemoryCitation } from "@/components/memory-citation";
import { ResurfacingCard } from "@/components/resurfacing-card";
import { notifyLoopsChanged } from "@/lib/commitments";
import {
  streamChat,
  getModels,
  chooseModel,
  getChats,
  getChatHistory,
  deleteChat,
  regenerateChat,
  rewindChatForEdit,
  uploadFile,
  exportChatPdf,
  getMemoryFacts,
  deleteMemoryFact,
  getOpenLoops,
  resolveLoop,
  type OpenLoop,
  type ModelKey,
  type ModelInfo,
  type ChatSummary,
  type ChatMessage,
  type UploadedAttachment,
  type UsedMemory,
  type ModelFallback,
} from "@/lib/api";

// One line per hour (index = local hour 0–23), tuned to the time of day.
const HOURLY_PROMPTS = [
  "What's still awake with you tonight?",       // 12am
  "What's keeping you up right now?",           // 1am
  "What's on your mind in these small hours?",  // 2am
  "What's stirring in the quiet of the night?", // 3am
  "What's with you before the dawn?",           // 4am
  "What's rising with you this early?",         // 5am
  "What's on your mind as the day begins?",     // 6am
  "What are you carrying into this morning?",   // 7am
  "What's on your mind this morning?",          // 8am
  "What's taking shape as your day starts?",    // 9am
  "What's occupying your morning?",             // 10am
  "What's on your mind before noon?",           // 11am
  "What's sitting with you midday?",            // 12pm
  "What's on your mind this afternoon?",        // 1pm
  "What's turning over in your afternoon?",     // 2pm
  "What's on your mind as the day settles?",    // 3pm
  "What's with you this late afternoon?",       // 4pm
  "What are you winding down with?",            // 5pm
  "What's on your mind this evening?",          // 6pm
  "What's settling in as evening falls?",       // 7pm
  "What's on your mind tonight?",               // 8pm
  "What's sitting with you tonight?",           // 9pm
  "What's sitting on your mind tonight?",       // 10pm
  "What's lingering as the night deepens?",     // 11pm
];

function promptForNow() {
  return HOURLY_PROMPTS[new Date().getHours()];
}

function dayPartForNow() {
  const h = new Date().getHours();
  if (h >= 5 && h < 12) return "This morning";
  if (h >= 12 && h < 17) return "This afternoon";
  if (h >= 17 && h < 21) return "This evening";
  return "Tonight";
}

const ACCEPT = ".pdf,.csv,.xlsx,.xls,.png,.jpg,.jpeg,.gif,.webp,image/*";

type Msg = {
  role: "user" | "assistant";
  content: string;
  usedMemories?: UsedMemory[];
  fallback?: ModelFallback;
  /** The user stopped this reply partway. */
  stopped?: boolean;
};

const ATTACHED_NOTE = /\n\nAttached: [^\n]*$/;
const ATTACHMENT_ONLY_MESSAGE = "Please look at the attached file.";
type Att = UploadedAttachment & { previewUrl?: string };

function toMsgs(history: ChatMessage[]): Msg[] {
  return history
    .filter((m) => m.role === "user" || m.role === "assistant")
    .map((m) => ({
      role: m.role,
      content: m.content,
      usedMemories: m.used_memories ?? undefined,
      stopped: m.status === "stopped",
    }));
}

function makeThreadId(prefix = "reflect") {
  return `${prefix}-${Math.random().toString(36).slice(2, 10)}`;
}

function isImage(type: string) {
  return ["png", "jpg", "jpeg", "gif", "webp", "bmp"].includes(type.toLowerCase());
}

export default function ReflectPage() {
  const [value, setValue] = useState("");
  const [messages, setMessages] = useState<Msg[]>([]);
  const [streaming, setStreaming] = useState(false);
  const [tool, setTool] = useState<string | null>(null);
  const [model, setModel] = useState<ModelKey>("");
  const [defaultModel, setDefaultModel] = useState<ModelKey>("");
  const [models, setModels] = useState<ModelInfo[]>([]);
  const [threadId, setThreadId] = useState<string>("");
  const [chats, setChats] = useState<ChatSummary[]>([]);
  const [attachments, setAttachments] = useState<Att[]>([]);
  const [uploading, setUploading] = useState(false);
  const [temporary, setTemporary] = useState(false);
  const [customizeOpen, setCustomizeOpen] = useState(false);
  const [webSearchEnabled, setWebSearchEnabled] = useState(true);
  const [isRecording, setIsRecording] = useState(false);
  const [speechSupported, setSpeechSupported] = useState(false);
  const [speakReplies, setSpeakReplies] = useState(false);
  const [synthSupported, setSynthSupported] = useState(false);
  const assistantTextRef = useRef("");
  const abortRef = useRef<AbortController | null>(null);
  const [editing, setEditing] = useState<{ index: number; text: string } | null>(null);
  const [copiedIndex, setCopiedIndex] = useState<number | null>(null);
  const [actionError, setActionError] = useState<string | null>(null);
  const [noticed, setNoticed] = useState<{ id: string; fact: string }[]>([]);
  const [loops, setLoops] = useState<OpenLoop[]>([]);
  const [loopBusyId, setLoopBusyId] = useState<string | null>(null);
  const shownFactIdsRef = useRef<Set<string>>(new Set());
  // Start with the 10pm line so server and first client render match, then
  // switch to the real hour after mount to avoid a hydration mismatch.
  const [prompt, setPrompt] = useState(HOURLY_PROMPTS[22]);
  const [dayPart, setDayPart] = useState("Tonight");
  const scrollRef = useRef<HTMLDivElement>(null);
  const fileRef = useRef<HTMLInputElement>(null);

  // Other pages link here with a chat to open (?chat=), a fresh chat (?new=1),
  // a temporary one (?temp=1), or a question to start with (?ask=). Without
  // any, keep a stable thread per browser so the conversation continues.
  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const chat = params.get("chat");
    const ask = params.get("ask");
    if (params.toString()) window.history.replaceState(null, "", "/reflect");
    if (ask) setValue(ask);
    if (chat) {
      selectChat(chat);
      return;
    }
    if (params.get("temp") === "1") {
      newChat(true);
      return;
    }
    if (params.get("new") === "1") {
      newChat(false);
      return;
    }
    let id = localStorage.getItem("ember_thread");
    if (!id) {
      id = makeThreadId();
      localStorage.setItem("ember_thread", id);
    }
    setThreadId(id);
    // Runs once on mount; selectChat/newChat only read state set here.
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);

  // Pick the line for the current hour, then refresh it on each hour boundary.
  useEffect(() => {
    setPrompt(promptForNow());
    setDayPart(dayPartForNow());
    let timer: ReturnType<typeof setTimeout>;
    const scheduleNextHour = () => {
      const now = new Date();
      const msToNextHour =
        (60 - now.getMinutes()) * 60_000 - now.getSeconds() * 1_000 - now.getMilliseconds();
      timer = setTimeout(() => {
        setPrompt(promptForNow());
        setDayPart(dayPartForNow());
        scheduleNextHour();
      }, msToNextHour);
    };
    scheduleNextHour();
    return () => clearTimeout(timer);
  }, []);

  useEffect(() => {
    // Start on the saved model while it is still offered, else the backend's default.
    // The backend checks which models are answering in the background, so the
    // first list may not know yet; ask again once the check has had time.
    const applyModels = (list: ModelInfo[]) => {
      setModels(list);
      const key = chooseModel(list, localStorage.getItem("ember_default_model"));
      setDefaultModel(key);
      setModel((cur) => (cur && list.some((m) => m.key === cur && m.available !== false) ? cur : key));
    };
    getModels()
      .then((list) => {
        applyModels(list);
        if (list.some((m) => m.available == null)) {
          setTimeout(() => getModels().then(applyModels).catch(() => {}), 25_000);
        }
      })
      .catch(() => setModels([]));
    loadChats();
    loadLoops();
  }, []);

  // Voice mode is entirely browser-native (Web Speech API) — no backend or
  // model involved, so it's feature-detected and just hides itself on
  // browsers without support (notably Firefox for speech-to-text).
  useEffect(() => {
    setSpeechSupported(!!((window as any).SpeechRecognition || (window as any).webkitSpeechRecognition));
    setSynthSupported("speechSynthesis" in window);
  }, []);

  function toggleRecording() {
    const SpeechRecognition = (window as any).SpeechRecognition || (window as any).webkitSpeechRecognition;
    if (!SpeechRecognition) return;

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
  }

  function speak(text: string) {
    if (!synthSupported || !text.trim()) return;
    // Light cleanup so the reader doesn't recite markdown syntax aloud.
    const clean = text
      .replace(/```[\s\S]*?```/g, "")
      .replace(/[#*_`>~]/g, "")
      .replace(/\[([^\]]+)\]\([^)]+\)/g, "$1");
    window.speechSynthesis.cancel();
    window.speechSynthesis.speak(new SpeechSynthesisUtterance(clean));
  }

  // New thread means a clean slate for "what Ember is noticing" — facts are
  // scoped server-side by session_id, so nothing from another conversation
  // can leak in, but the locally-shown set still needs to reset.
  useEffect(() => {
    shownFactIdsRef.current = new Set();
    setNoticed([]);
  }, [threadId]);

  // Extraction is a single background LLM call that typically lands a few
  // seconds after the reply finishes — no push mechanism exists in this app,
  // so (matching the polling pattern used elsewhere, e.g. resurfacing) check
  // twice rather than guess one fixed delay.
  function pollForNoticedFacts(forThreadId: string) {
    [2000, 6000].forEach((delay) => {
      setTimeout(async () => {
        if (forThreadId !== threadId) return; // user moved on to another thread
        try {
          const facts = await getMemoryFacts(forThreadId);
          const fresh = facts.filter((f) => !shownFactIdsRef.current.has(f.id));
          if (fresh.length === 0) return;
          fresh.forEach((f) => shownFactIdsRef.current.add(f.id));
          setNoticed((prev) => [...prev, ...fresh.map((f) => ({ id: f.id, fact: f.fact }))].slice(-5));
        } catch {
          /* extraction visibility is a bonus, not critical */
        }
      }, delay);
    });
  }

  function loadLoops() {
    getOpenLoops()
      .then(setLoops)
      .catch(() => {
        /* the chat works fine without the reminder strip */
      });
  }

  async function closeLoop(id: string, status: "done" | "dropped") {
    setLoopBusyId(id);
    try {
      await resolveLoop(id, status);
      setLoops((prev) => prev.filter((l) => l.id !== id));
      notifyLoopsChanged();
    } catch {
      // leave it listed so the user can retry
    } finally {
      setLoopBusyId(null);
    }
  }

  function dismissNoticed(id: string) {
    setNoticed((prev) => prev.filter((n) => n.id !== id));
  }

  // "Don't keep that": the fact was just learned from this chat, so forgetting
  // it is the undo.
  async function forgetNoticed(id: string) {
    try {
      await deleteMemoryFact(id);
      dismissNoticed(id);
    } catch {
      /* leave the chip so the user can retry */
    }
  }

  function changeDefaultModel(key: ModelKey) {
    setDefaultModel(key);
    setModel(key);
    localStorage.setItem("ember_default_model", key);
  }

  useEffect(() => {
    scrollRef.current?.scrollTo({ top: scrollRef.current.scrollHeight, behavior: "smooth" });
  }, [messages, streaming]);

  function loadChats() {
    getChats().then(setChats).catch(() => setChats([]));
  }

  function newChat(temp = false) {
    const id = makeThreadId(temp ? "temp" : "reflect");
    setThreadId(id);
    setMessages([]);
    setAttachments([]);
    setValue("");
    setTemporary(temp);
    setModel(defaultModel);
    if (!temp) localStorage.setItem("ember_thread", id);
  }

  async function selectChat(id: string) {
    setThreadId(id);
    setTemporary(false);
    setAttachments([]);
    localStorage.setItem("ember_thread", id);
    try {
      setMessages(toMsgs(await getChatHistory(id)));
    } catch {
      setMessages([]);
    }
  }

  async function removeChat(id: string) {
    try {
      await deleteChat(id);
    } catch {
      /* ignore */
    }
    setChats((c) => c.filter((x) => x.id !== id));
    if (id === threadId) newChat();
  }

  async function onFiles(list: FileList | null) {
    if (!list || !threadId) return;
    setUploading(true);
    for (const file of Array.from(list)) {
      const previewUrl = file.type.startsWith("image/") ? URL.createObjectURL(file) : undefined;
      try {
        const att = await uploadFile(file, threadId);
        setAttachments((a) => [...a, { ...att, previewUrl }]);
      } catch {
        if (previewUrl) URL.revokeObjectURL(previewUrl);
      }
    }
    setUploading(false);
    if (fileRef.current) fileRef.current.value = "";
  }

  function removeAttachment(id: string) {
    setAttachments((x) => {
      const target = x.find((f) => f.id === id);
      if (target?.previewUrl) URL.revokeObjectURL(target.previewUrl);
      return x.filter((f) => f.id !== id);
    });
  }

  function toggleTemporary() {
    newChat(!temporary);
  }

  const [exporting, setExporting] = useState(false);
  async function downloadPdf() {
    if (exporting || messages.length === 0) return;
    setExporting(true);
    try {
      const title =
        messages.find((m) => m.role === "user")?.content.slice(0, 60) || "Ember conversation";
      const blob = await exportChatPdf(title, messages);
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = "ember-conversation.pdf";
      a.click();
      URL.revokeObjectURL(url);
    } catch {
      /* ignore */
    } finally {
      setExporting(false);
    }
  }

  async function send() {
    const text = value.trim();
    if ((!text && attachments.length === 0) || streaming || !threadId) return;
    setValue("");
    const attNote =
      attachments.length > 0
        ? `\n\nAttached: ${attachments.map((a) => a.filename).join(", ")}`
        : "";
    attachments.forEach((a) => a.previewUrl && URL.revokeObjectURL(a.previewUrl));
    setAttachments([]);
    await runTurn(text || ATTACHMENT_ONLY_MESSAGE, text + attNote);
  }

  /** Send one message and stream the reply into a new user/assistant pair. */
  async function runTurn(message: string, shown: string, regenerate = false) {
    setActionError(null);
    setEditing(null);
    setMessages((m) => [
      ...m,
      { role: "user", content: shown },
      { role: "assistant", content: "" },
    ]);
    setStreaming(true);
    setTool(null);
    assistantTextRef.current = "";
    const controller = new AbortController();
    abortRef.current = controller;

    try {
      await streamChat(
        { message, thread_id: threadId, model_key: model, temporary, enable_web_search: webSearchEnabled, regenerate },
        (e) => {
          if ("text" in e) {
            assistantTextRef.current += e.text;
            setMessages((m) => {
              const copy = [...m];
              copy[copy.length - 1] = {
                ...copy[copy.length - 1],
                role: "assistant",
                content: copy[copy.length - 1].content + e.text,
              };
              return copy;
            });
          } else if ("tool_start" in e) {
            setTool(e.tool_start);
          } else if ("tool_end" in e) {
            setTool(null);
          } else if ("model_fallback" in e) {
            setMessages((m) => {
              const copy = [...m];
              copy[copy.length - 1] = { ...copy[copy.length - 1], fallback: e.model_fallback };
              return copy;
            });
            // Don't send the next message to the model that just failed.
            setModel(e.model_fallback.used);
          } else if ("memory_used" in e) {
            setMessages((m) => {
              const copy = [...m];
              copy[copy.length - 1] = { ...copy[copy.length - 1], usedMemories: e.memory_used };
              return copy;
            });
          } else if ("error" in e) {
            setMessages((m) => {
              const copy = [...m];
              copy[copy.length - 1] = { role: "assistant", content: "Something went wrong reaching Ember. Try again in a moment." };
              return copy;
            });
          }
        },
        controller.signal
      );
    } catch {
      if (controller.signal.aborted) {
        // Keep what arrived; the server saves the same text as a stopped reply.
        setMessages((m) => {
          const copy = [...m];
          copy[copy.length - 1] = { ...copy[copy.length - 1], stopped: true };
          return copy;
        });
      } else {
        setMessages((m) => {
          const copy = [...m];
          copy[copy.length - 1] = { role: "assistant", content: "Couldn't reach Ember. Check your connection and try again." };
          return copy;
        });
      }
    } finally {
      abortRef.current = null;
      setStreaming(false);
      setTool(null);
      if (speakReplies && !controller.signal.aborted) speak(assistantTextRef.current);
      if (!temporary) {
        loadChats();
        pollForNoticedFacts(threadId);
        // The message may have added a commitment or reported finishing one;
        // extraction runs in the background, so give it a moment to land.
        setTimeout(() => {
          loadLoops();
          notifyLoopsChanged();
        }, 4000);
      }
    }
  }

  function stop() {
    abortRef.current?.abort();
  }

  // Esc stops a reply that's still coming.
  useEffect(() => {
    if (!streaming) return;
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") abortRef.current?.abort();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [streaming]);

  /** Ask the last message again, with whichever model is picked now. */
  async function regenerate() {
    if (streaming || temporary || !threadId) return;
    const lastUser = messages.map((m) => m.role).lastIndexOf("user");
    if (lastUser < 0) return;
    setActionError(null);
    try {
      const { message } = await regenerateChat(threadId);
      const local = messages[lastUser].content;
      if (message === ATTACHMENT_ONLY_MESSAGE || local.replace(ATTACHED_NOTE, "") === message) {
        setMessages((m) => m.slice(0, lastUser));
        await runTurn(message, local, true);
      } else {
        // This screen and the server disagree about the last message (a send
        // that never arrived): show what the server has, then ask that.
        await reloadHistory();
        await runTurn(message, message, true);
      }
    } catch {
      setActionError("Couldn't regenerate that reply. Try again in a moment.");
    }
  }

  /** Replace one of the user's messages and continue from it. */
  async function saveEdit() {
    if (!editing || streaming || temporary || !threadId) return;
    const text = editing.text.trim();
    if (!text) return;
    const index = editing.index;
    const userIndex = messages.slice(0, index).filter((m) => m.role === "user").length;
    setActionError(null);
    try {
      await rewindChatForEdit(threadId, userIndex);
      setMessages((m) => m.slice(0, index));
      await runTurn(text, text);
    } catch {
      setActionError("Couldn't edit that message. Try again in a moment.");
    }
  }

  async function reloadHistory() {
    setMessages(toMsgs(await getChatHistory(threadId)));
  }

  function copyMessage(i: number) {
    navigator.clipboard?.writeText(messages[i].content).then(() => {
      setCopiedIndex(i);
      setTimeout(() => setCopiedIndex((c) => (c === i ? null : c)), 1500);
    });
  }

  const started = messages.length > 0;

  return (
    <div className="h-[100dvh] overflow-hidden">
      <Sidebar
        chats={chats}
        activeId={threadId}
        onNewChat={() => newChat(false)}
        onSelectChat={selectChat}
        onDeleteChat={removeChat}
        onOpenCustomize={() => setCustomizeOpen(true)}
      />

      <CustomizePanel
        open={customizeOpen}
        onClose={() => setCustomizeOpen(false)}
        models={models}
        defaultModel={defaultModel}
        onDefaultModelChange={changeDefaultModel}
      />

      <main className="relative flex h-[100dvh] w-full flex-col items-center overflow-hidden bg-background px-6 md:pl-64">

        {/* Export PDF (top-right, only with a conversation) */}
        {started && (
          <button
            onClick={downloadPdf}
            data-cursor="hot"
            title="Download this conversation as a PDF"
            className="absolute right-5 top-16 z-20 flex items-center gap-2 rounded-full border border-border-soft bg-surface/60 px-3 py-1.5 text-[12px] text-muted backdrop-blur transition-colors hover:text-foreground disabled:opacity-50"
            disabled={exporting}
          >
            <svg width="15" height="15" viewBox="0 0 24 24" fill="none" aria-hidden>
              <path d="M12 3v12m0 0l-4-4m4 4l4-4M5 21h14" stroke="currentColor" strokeWidth="1.8" strokeLinecap="round" strokeLinejoin="round" />
            </svg>
            <span className="hidden sm:inline">{exporting ? "Exporting…" : "PDF"}</span>
          </button>
        )}

        {/* Temporary-chat toggle (top-right) */}
        <button
          onClick={toggleTemporary}
          data-cursor="hot"
          title={temporary ? "Temporary chat is on — nothing is saved" : "Start a temporary chat"}
          className={`absolute right-5 top-5 z-20 flex items-center gap-2 rounded-full border px-3 py-1.5 text-[12px] backdrop-blur transition-colors ${
            temporary
              ? "border-ember-amber/50 bg-ember-amber/10 text-ember-gold"
              : "border-border-soft bg-surface/60 text-muted hover:text-foreground"
          }`}
        >
          {/* ghost / incognito icon */}
          <svg width="16" height="16" viewBox="0 0 24 24" fill="none" aria-hidden>
            <path d="M12 3a7 7 0 0 0-7 7v9l2.5-1.5L10 20l2-1.5L14 20l2.5-1.5L19 19v-9a7 7 0 0 0-7-7z" stroke="currentColor" strokeWidth="1.7" strokeLinejoin="round" />
            <circle cx="9.5" cy="10.5" r="1" fill="currentColor" />
            <circle cx="14.5" cy="10.5" r="1" fill="currentColor" />
          </svg>
          <span className="hidden sm:inline">{temporary ? "Temporary" : "Temporary chat"}</span>
        </button>

        <motion.div
          initial={{ opacity: 0, y: 20 }}
          animate={{ opacity: 1, y: 0 }}
          transition={{ duration: 0.9, ease: [0.16, 1, 0.3, 1] }}
          className={`relative z-10 flex min-h-0 w-full max-w-3xl flex-1 flex-col ${
            started ? "pt-20 pb-6" : "justify-center"
          }`}
        >
          {!started && !temporary && <ResurfacingCard />}

          {!started && (
            <div className="mb-10 text-center">
              <p className="font-mono text-[11px] uppercase tracking-[0.35em] text-faint">
                {temporary ? "Temporary" : dayPart}
              </p>
              <h1 className="mx-auto mt-5 max-w-2xl font-display text-5xl font-semibold leading-[1.05] tracking-tight text-foreground sm:text-6xl">
                {prompt}
              </h1>
              <p className="mt-5 text-[15px] text-muted">
                A quiet space to think out loud — Ember keeps what matters.
              </p>
            </div>
          )}

          {/* Conversation */}
          {started && (
            <div ref={scrollRef} data-lenis-prevent className="mb-4 min-h-0 flex-1 space-y-5 overflow-y-auto pr-1">
              <AnimatePresence initial={false}>
                {messages.map((m, i) => {
                  const isLast = i === messages.length - 1;
                  const canRewind = !streaming && !temporary;
                  const isEditing = editing?.index === i;
                  return (
                  <motion.div
                    key={i}
                    initial={{ opacity: 0, y: 8 }}
                    animate={{ opacity: 1, y: 0 }}
                    className={m.role === "user" ? "flex justify-end" : "flex justify-start"}
                  >
                    <div className={`group flex max-w-[85%] flex-col ${m.role === "user" ? "items-end" : "items-start"} ${isEditing ? "w-full" : ""}`}>
                    {isEditing ? (
                      <div className="w-full rounded-2xl border border-border-soft bg-surface/80 p-2">
                        <textarea
                          autoFocus
                          value={editing.text}
                          onChange={(e) => setEditing({ index: i, text: e.target.value })}
                          onKeyDown={(e) => {
                            if (e.key === "Enter" && !e.shiftKey) {
                              e.preventDefault();
                              saveEdit();
                            } else if (e.key === "Escape") {
                              setEditing(null);
                            }
                          }}
                          rows={Math.min(8, Math.max(2, editing.text.split("\n").length))}
                          className="w-full resize-none bg-transparent px-2 py-1.5 text-[15px] leading-relaxed text-foreground focus:outline-none"
                        />
                        <div className="flex items-center justify-between gap-2 px-1 pb-0.5">
                          <span className="font-mono text-[11px] text-faint">replies after this message are replaced</span>
                          <div className="flex gap-2">
                            <button
                              type="button"
                              onClick={() => setEditing(null)}
                              className="rounded-full px-3 py-1 text-[13px] text-muted transition-colors hover:text-foreground"
                            >
                              Cancel
                            </button>
                            <button
                              type="button"
                              onClick={saveEdit}
                              disabled={!editing.text.trim()}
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
                            {m.stopped && (
                              <p className="mt-2 font-mono text-[11px] text-faint">Stopped</p>
                            )}
                            {m.fallback && (
                              <p className="mt-2 font-mono text-[11px] text-faint">
                                {m.fallback.requested_label} didn&apos;t answer, so {m.fallback.used_label} replied.
                              </p>
                            )}
                            {m.usedMemories && m.usedMemories.length > 0 && (
                              <MemoryCitation memories={m.usedMemories} />
                            )}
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

                    {/* Message actions: shown on hover, and always on the last reply */}
                    {!isEditing && !(streaming && isLast) && (
                      <div
                        className={`mt-1 flex items-center gap-0.5 transition-opacity focus-within:opacity-100 group-hover:opacity-100 ${
                          isLast && m.role === "assistant" ? "opacity-100" : "opacity-0"
                        }`}
                      >
                        {m.role === "assistant" && m.content && (
                          <MsgAction label={copiedIndex === i ? "Copied" : "Copy"} onClick={() => copyMessage(i)}>
                            {copiedIndex === i ? (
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
                          <MsgAction label="Regenerate" onClick={regenerate}>
                            <path d="M20 11a8 8 0 1 0-2.3 5.7M20 4v7h-7" />
                          </MsgAction>
                        )}
                        {m.role === "user" && canRewind && (
                          <MsgAction
                            label="Edit"
                            onClick={() => setEditing({ index: i, text: m.content.replace(ATTACHED_NOTE, "") })}
                          >
                            <path d="M4 20h4L19 9l-4-4L4 16v4zM13.5 6.5l4 4" />
                          </MsgAction>
                        )}
                      </div>
                    )}
                    </div>
                  </motion.div>
                  );
                })}
              </AnimatePresence>
            </div>
          )}

          {/* What Ember is noticing — a small, dismissible trace of facts just extracted from this conversation */}
          <AnimatePresence>
            {loops.length > 0 && (
              <motion.div
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: "auto" }}
                exit={{ opacity: 0, height: 0 }}
                className="mb-2 space-y-1.5"
              >
                {loops.slice(0, 3).map((l) => (
                  <div
                    key={l.id}
                    className="flex items-center gap-2 rounded-lg border border-border-soft bg-raised/70 px-2.5 py-1.5 text-[12px] text-muted"
                  >
                    <span
                      className={`h-1.5 w-1.5 shrink-0 rounded-full ${
                        l.overdue ? "bg-ember-amber" : "bg-border-soft"
                      }`}
                    />
                    <span className="min-w-0 flex-1 truncate">
                      you said you&apos;d {l.description}
                      {l.due_hint ? ` — ${l.due_hint}` : ""}
                    </span>
                    <button
                      type="button"
                      disabled={loopBusyId === l.id}
                      onClick={() => closeLoop(l.id, "done")}
                      className="shrink-0 font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground disabled:opacity-40"
                    >
                      done
                    </button>
                    <button
                      type="button"
                      disabled={loopBusyId === l.id}
                      onClick={() => closeLoop(l.id, "dropped")}
                      aria-label="Drop this"
                      className="shrink-0 text-faint transition-colors hover:text-foreground disabled:opacity-40"
                    >
                      ×
                    </button>
                  </div>
                ))}
              </motion.div>
            )}

            {noticed.length > 0 && (
              <motion.div
                initial={{ opacity: 0, height: 0 }}
                animate={{ opacity: 1, height: "auto" }}
                exit={{ opacity: 0, height: 0 }}
                className="mb-2 flex flex-wrap gap-2"
              >
                {noticed.map((n) => (
                  <span
                    key={n.id}
                    className="inline-flex max-w-[340px] items-center gap-2 rounded-lg border border-border-soft bg-raised/70 py-1.5 pl-2.5 pr-2 text-[12px] text-muted"
                  >
                    <span className="h-1.5 w-1.5 shrink-0 rounded-full bg-ember-amber/70" />
                    <span className="truncate" title={n.fact}>remembered: {n.fact}</span>
                    <button
                      type="button"
                      onClick={() => forgetNoticed(n.id)}
                      title="Don't keep this memory"
                      className="shrink-0 font-mono text-[10px] uppercase tracking-widest text-faint transition-colors hover:text-foreground"
                    >
                      undo
                    </button>
                    <button
                      type="button"
                      onClick={() => dismissNoticed(n.id)}
                      aria-label="Dismiss"
                      className="shrink-0 text-faint transition-colors hover:text-foreground"
                    >
                      ×
                    </button>
                  </span>
                ))}
              </motion.div>
            )}
          </AnimatePresence>

          {actionError && (
            <p role="alert" className="mb-2 text-center text-[12px] text-muted">{actionError}</p>
          )}

          {/* Composer */}
          <div className="rounded-[32px] border border-border-soft bg-surface/50 p-3 shadow-[0_8px_40px_rgba(0,0,0,0.6)] backdrop-blur-xl transition-colors focus-within:border-white/20 focus-within:shadow-[0_0_36px_rgba(255,255,255,0.06)]">
            {/* Attachment chips (file names show in the composer corner) */}
            <AnimatePresence>
              {(attachments.length > 0 || uploading) && (
                <motion.div
                  initial={{ opacity: 0, height: 0 }}
                  animate={{ opacity: 1, height: "auto" }}
                  exit={{ opacity: 0, height: 0 }}
                  className="flex flex-wrap gap-2 px-3 pt-2"
                >
                  {attachments.map((a) => (
                    <span
                      key={a.id}
                      className="inline-flex max-w-[220px] items-center gap-2 rounded-lg border border-border-soft bg-raised/70 py-1.5 pl-1.5 pr-2.5 text-[12px] text-foreground"
                    >
                      {a.previewUrl ? (
                        // eslint-disable-next-line @next/next/no-img-element
                        <img src={a.previewUrl} alt={a.filename} className="h-7 w-7 shrink-0 rounded object-cover" />
                      ) : (
                        <span className={`grid h-7 w-7 shrink-0 place-items-center rounded ${isImage(a.type) ? "bg-ember-coral/20 text-ember-coral" : "bg-ember-amber/15 text-ember-amber"}`}>
                          <svg width="13" height="13" viewBox="0 0 24 24" fill="none" aria-hidden>
                            {isImage(a.type) ? (
                              <path d="M4 5h16v14H4zM4 15l4-4 4 4 3-3 5 5" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
                            ) : (
                              <path d="M14 3v5h5M7 3h8l5 5v13H7z" stroke="currentColor" strokeWidth="1.8" strokeLinejoin="round" />
                            )}
                          </svg>
                        </span>
                      )}
                      <span className="truncate">{a.filename}</span>
                      <button
                        onClick={() => removeAttachment(a.id)}
                        className="shrink-0 text-faint hover:text-ember-coral"
                        aria-label="Remove attachment"
                      >
                        <svg width="12" height="12" viewBox="0 0 24 24" fill="none"><path d="M6 6l12 12M18 6L6 18" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>
                      </button>
                    </span>
                  ))}
                  {uploading && (
                    <span className="inline-flex items-center gap-2 rounded-lg border border-border-soft bg-raised/70 px-2.5 py-1.5 text-[12px] text-muted">
                      <span className="h-1.5 w-1.5 animate-flicker rounded-full bg-ember-amber" />
                      uploading…
                    </span>
                  )}
                </motion.div>
              )}
            </AnimatePresence>

            <textarea
              value={value}
              onChange={(e) => setValue(e.target.value)}
              onKeyDown={(e) => {
                if (e.key === "Enter" && !e.shiftKey) {
                  e.preventDefault();
                  send();
                }
              }}
              rows={started ? 2 : 5}
              placeholder="Tell Ember anything. It will remember what matters."
              className="w-full resize-none bg-transparent px-5 py-4 text-[17px] leading-relaxed text-foreground placeholder:text-faint focus:outline-none"
            />

            <div className="flex items-center justify-between gap-2 px-3 pb-2">
              <div className="flex min-w-0 items-center gap-2">
                {/* Upload button */}
                <input
                  ref={fileRef}
                  type="file"
                  multiple
                  accept={ACCEPT}
                  className="hidden"
                  onChange={(e) => onFiles(e.target.files)}
                />
                <button
                  onClick={() => fileRef.current?.click()}
                  data-cursor="hot"
                  title="Attach PDF, Excel, CSV or image"
                  className="grid h-9 w-9 shrink-0 place-items-center rounded-full border border-border-soft bg-surface/60 text-muted transition-colors hover:border-ember-amber/40 hover:text-foreground"
                >
                  <svg width="18" height="18" viewBox="0 0 24 24" fill="none"><path d="M12 5v14M5 12h14" stroke="currentColor" strokeWidth="2" strokeLinecap="round" /></svg>
                </button>
                {speechSupported && (
                  <button
                    type="button"
                    onClick={toggleRecording}
                    data-cursor="hot"
                    title={isRecording ? "Listening…" : "Voice input"}
                    className={`grid h-9 w-9 shrink-0 place-items-center rounded-full border transition-colors ${isRecording ? 'border-ember-amber/40 bg-ember-amber/10 text-ember-amber' : 'border-border-soft bg-surface/60 text-muted hover:border-ember-amber/40 hover:text-foreground'}`}
                  >
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <path d="M12 2a3 3 0 0 0-3 3v7a3 3 0 0 0 6 0V5a3 3 0 0 0-3-3z" />
                      <path d="M19 10v2a7 7 0 0 1-14 0v-2" />
                      <line x1="12" y1="19" x2="12" y2="23" />
                      <line x1="8" y1="23" x2="16" y2="23" />
                    </svg>
                  </button>
                )}
                {synthSupported && (
                  <button
                    type="button"
                    onClick={() => {
                      if (speakReplies) window.speechSynthesis.cancel();
                      setSpeakReplies(!speakReplies);
                    }}
                    data-cursor="hot"
                    title={speakReplies ? "Speak replies: on" : "Speak replies: off"}
                    className={`grid h-9 w-9 shrink-0 place-items-center rounded-full border transition-colors ${speakReplies ? 'border-ember-amber/40 bg-ember-amber/10 text-ember-amber' : 'border-border-soft bg-surface/60 text-muted hover:border-ember-amber/40 hover:text-foreground'}`}
                  >
                    <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                      <polygon points="11 5 6 9 2 9 2 15 6 15 11 19 11 5" />
                      {speakReplies && <path d="M15.5 8.5a5 5 0 0 1 0 7" />}
                    </svg>
                  </button>
                )}
                <button
                  type="button"
                  onClick={() => setWebSearchEnabled(!webSearchEnabled)}
                  className={`grid h-9 w-9 shrink-0 place-items-center rounded-full border transition-colors ${webSearchEnabled ? 'border-ember-amber/40 bg-ember-amber/10 text-ember-amber hover:bg-ember-amber/20' : 'border-border-soft bg-surface/60 text-muted hover:border-ember-amber/40 hover:text-foreground'}`}
                  title={webSearchEnabled ? "Web Search enabled" : "Web Search disabled"}
                >
                  <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" strokeLinecap="round" strokeLinejoin="round">
                    <circle cx="12" cy="12" r="10"></circle>
                    <line x1="2" y1="12" x2="22" y2="12"></line>
                    <path d="M12 2a15.3 15.3 0 0 1 4 10 15.3 15.3 0 0 1-4 10 15.3 15.3 0 0 1-4-10 15.3 15.3 0 0 1 4-10z"></path>
                  </svg>
                </button>
                <ModelPicker models={models} value={model} onChange={setModel} />
                <span className="hidden truncate font-mono text-[11px] text-faint sm:inline">
                  {temporary ? "temporary · not saved" : "private · remembered"}
                </span>
              </div>
              {streaming ? (
                <button
                  type="button"
                  data-cursor="hot"
                  onClick={stop}
                  title="Stop the reply (Esc)"
                  className="flex shrink-0 items-center gap-2 rounded-full border border-border-soft bg-surface px-4 py-2 text-sm font-medium text-foreground transition-colors hover:border-foreground/40"
                >
                  <span className="h-2.5 w-2.5 rounded-[2px] bg-foreground" aria-hidden />
                  Stop
                </button>
              ) : (
                <button
                  data-cursor="hot"
                  onClick={send}
                  disabled={!value.trim() && attachments.length === 0}
                  className="shrink-0 rounded-full bg-foreground px-5 py-2 text-sm font-medium text-void transition-transform enabled:hover:scale-[1.03] disabled:opacity-30"
                >
                  Reflect
                </button>
              )}
            </div>
          </div>
        </motion.div>
      </main>
    </div>
  );
}

/** A small icon button under a message (copy, regenerate, edit). */
function MsgAction({
  label,
  onClick,
  children,
}: {
  label: string;
  onClick: () => void;
  children: React.ReactNode;
}) {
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
