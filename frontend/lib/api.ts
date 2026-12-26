/**
 * Ember — API client for the FastAPI memory-agent backend.
 * One typed function per backend task. Base URL is configurable via
 * NEXT_PUBLIC_API_URL (defaults to the local backend on :8080).
 */

import { EmberError, GENERIC_MESSAGE, errorFromResponse, isAbort, networkError } from "@/lib/errors";

export const API_BASE =
  process.env.NEXT_PUBLIC_API_URL?.replace(/\/$/, "") || "http://localhost:8080";

async function getAuthToken(): Promise<string | null> {
  if (typeof window !== "undefined") {
    const { getSession } = await import("next-auth/react");
    const session = await getSession();
    return (session as any)?.backendToken || null;
  }
  return null;
}

/**
 * A 401 means the session token the backend was handed is missing/expired/invalid.
 * There's nothing a retry or a generic error message can do about that — the only
 * correct move is to drop the (already-dead) client session and send the user back
 * to /login, rather than surface it as "couldn't reach Ember".
 */
async function handleUnauthorized(): Promise<void> {
  if (typeof window !== "undefined") {
    const { signOut } = await import("next-auth/react");
    await signOut({ callbackUrl: "/login" });
  }
}

async function authHeaders(extra?: Record<string, string>): Promise<Record<string, string>> {
  const token = await getAuthToken();
  const headers: Record<string, string> = { ...extra };
  if (token) headers["Authorization"] = `Bearer ${token}`;
  return headers;
}

/** Shared fetch wrapper: attaches the bearer token and redirects to /login on 401. */
async function authFetch(path: string, init: RequestInit = {}): Promise<Response> {
  const headers = await authHeaders(init.headers as unknown as Record<string, string> | undefined);
  const res = await publicFetch(`${API_BASE}${path}`, { ...init, headers });
  if (res.status === 401) {
    await handleUnauthorized();
    throw new EmberError("Your session ended. Sign in again to continue.", 401);
  }
  return res;
}

/** fetch, with a failure to reach the server turned into a message for people. */
async function publicFetch(url: string, init: RequestInit = {}): Promise<Response> {
  try {
    return await fetch(url, init);
  } catch (e) {
    if (isAbort(e)) throw e;
    throw networkError();
  }
}

async function getJSON<T>(path: string): Promise<T> {
  const res = await authFetch(path, { cache: "no-store" });
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

async function postJSON<T>(path: string, body: unknown): Promise<T> {
  const res = await authFetch(path, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

// ---------------------------------------------------------------------------
// Welcome steps and the user's own settings (name, how Ember replies)
// ---------------------------------------------------------------------------
export type OnboardingStatus = {
  done: boolean;
  display_name: string | null;
  reply_style: string | null;
  /** How many memories Ember holds; small means the user is just starting. */
  facts: number;
};

export type OnboardingAnswers = {
  display_name: string;
  work: string;
  focus: string;
  reply_style: string;
};

export type OnboardingLearned = {
  /** Ember is still reading the answers (a model call that can take a minute). */
  extracting: boolean;
  facts: { id: string; fact: string }[];
  commitments: { id: string; description: string; due_hint: string | null }[];
};

export type OnboardingResult = OnboardingLearned & {
  memory_paused: boolean;
  display_name: string | null;
  reply_style: string | null;
};

export type MyProfile = { display_name: string | null; reply_style: string | null };

export const getOnboarding = () => getJSON<OnboardingStatus>("/onboarding");
export const completeOnboarding = (answers: OnboardingAnswers) =>
  postJSON<OnboardingResult>("/onboarding", answers);
export const getOnboardingLearned = () => getJSON<OnboardingLearned>("/onboarding/learned");
export const skipOnboarding = () => postJSON<{ done: boolean }>("/onboarding/skip", {});
export const getMyProfile = () => getJSON<MyProfile>("/me/profile");

/** Omit a field to leave it; pass "" to clear it. */
export const updateMyProfile = (update: Partial<{ display_name: string; reply_style: string }>) =>
  sendJSON<MyProfile>("/me/profile", "PUT", update);

// ---------------------------------------------------------------------------
// Auth  (task: create an account / verify credentials)
// ---------------------------------------------------------------------------
/** Registers a new account. Throws with the backend's own message on failure
 * (duplicate email, weak password, etc.) so the signup form can show it as-is. */
export async function registerAccount(email: string, password: string): Promise<{ id: string; email: string }> {
  const res = await publicFetch(`${API_BASE}/auth/register`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ email, password }),
  });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't create your account. Try again.");
  return res.json();
}

/** Permanently deletes the signed-in account and everything it owns. Irreversible. */
export async function deleteAccount(): Promise<void> {
  const res = await authFetch("/users/me", { method: "DELETE" });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't delete your account. Try again.");
}

/** Wipes every stored memory (semantic facts + procedural workflows) for this user. Irreversible. */
export async function clearAllMemory(): Promise<void> {
  const res = await authFetch("/memory/clear", { method: "DELETE" });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't clear your memory. Try again.");
}

/** Downloads everything Ember remembers about this user as a JSON file. */
export async function exportUserData(): Promise<Blob> {
  const res = await authFetch("/export/data");
  if (!res.ok) throw await errorFromResponse(res, "Couldn't export your data. Try again.");
  return res.blob();
}

export type ImportSummary = {
  projects: number;
  chats: number;
  messages: number;
  semantic_facts: number;
  procedural_workflows: number;
};

/** Replays a previously-exported JSON bundle back into this account. Additive
 * only — never deletes or overwrites existing data. */
export async function importUserData(file: File): Promise<ImportSummary> {
  const text = await file.text();
  let bundle: unknown;
  try {
    bundle = JSON.parse(text);
  } catch {
    throw new EmberError("That file isn't an Ember export. Choose the file Ember downloaded for you.");
  }
  const res = await postJSON<{ status: string; imported: ImportSummary }>("/import/data", bundle);
  return res.imported;
}

// ---------------------------------------------------------------------------
// Types
// ---------------------------------------------------------------------------
/** How long a fact is expected to stay true, as the extractor judged it. */
export type Durability = "stable" | "slow" | "transient";

export type SemanticMemory = {
  id: string;
  timestamp: string | null;
  confidence: number | null;
  fact: string;
  category: string;
  entity: string;
  pinned: boolean;
  durability?: Durability | null;
  /** When a transient fact stops being true (ISO), if Ember knows. */
  valid_until?: string | null;
  /** The phrase the end date was read from, e.g. "until 18 January". */
  valid_until_hint?: string | null;
  session_id?: string | null;
  /** "mcp:Cursor" when an AI tool stored it over MCP rather than in chat. */
  learned_via?: string | null;
  /** When Ember deletes this memory (ISO), if it has a date. */
  expires_at?: string | null;
  /** Who set the date. "user" with no date means the user chose to keep it. */
  expiry_source?: ExpirySource | null;
  /** Ember never brings this up on its own. */
  no_resurface?: boolean;
};

export type ExpirySource = "user" | "chat" | "mcp" | "policy";

export type ExpiryState = { id: string; expires_at: string | null; expiry_source: ExpirySource | null; no_resurface: boolean };

export type EpisodicMemory = {
  id: string;
  timestamp: string | null;
  confidence: number;
  summary: string;
  participants: string[];
  relevanceScore: number;
  sourceConversationId: string;
  tags: string[];
};

export type MemoryStats = {
  semantic_count: number;
  procedural_count: number;
  /** Beliefs that have been replaced by a newer version. */
  revised_count?: number;
  oldest_memory: string | null;
  newest_memory: string | null;
  avg_confidence: number | null;
};

export type ChatSummary = { id: string; title: string; updated_at: string };

/** A memory Ember drew on to answer — the "why I know this" provenance chip.
 * `id` is the source memory id (semantic_facts / procedural_workflows), so it
 * can be resolved back to the conversation it was learned in. */
export type UsedMemory = {
  id: string;
  memory_type: string;
  content: string;
  timestamp: string | null;
  session_id?: string | null;
};

/** One message from the exchange a memory was extracted from. */
export type MemorySourceMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  truncated: boolean;
  timestamp: string | null;
  is_anchor: boolean;
};

/** The conversation moment behind a memory — the provenance click-through.
 * `messages` is empty when the memory predates session provenance or its
 * thread has since been deleted. */
export type MemorySource = {
  id: string;
  memory_type: string;
  content: string;
  category: string | null;
  entity: string | null;
  confidence: number | null;
  /** When the memory was first learned — what the citation cites. */
  timestamp: string | null;
  /** When it was most recently re-derived or reinforced. */
  last_reinforced: string | null;
  session_id: string | null;
  session_title: string | null;
  messages: MemorySourceMessage[];
  learned_via?: string | null;
};

/** "mcp:Cursor" -> "Cursor": the AI tool that stored a memory over MCP. */
export function learnedViaApp(learnedVia?: string | null): string | null {
  return learnedVia?.startsWith("mcp:") ? learnedVia.slice(4) || "an AI tool" : null;
}

export const getMemorySource = (id: string) =>
  getJSON<MemorySource>(`/memory/facts/${encodeURIComponent(id)}/source`);

export type ChatMessage = {
  id: string;
  role: "user" | "assistant";
  content: string;
  timestamp: string;
  used_memories?: UsedMemory[] | null;
  /** "stopped" when the user stopped this reply partway. */
  status?: string | null;
};

export type ProjectSummary = {
  id: string;
  title: string;
  description: string;
  instructions: string;
  updated_at: string;
};

// ---------------------------------------------------------------------------
// Memory  (task: recall what Ember knows)
// ---------------------------------------------------------------------------
export const getSemanticMemories = () =>
  getJSON<SemanticMemory[]>("/memory/semantic");

export const getEpisodicMemories = () =>
  getJSON<EpisodicMemory[]>("/memory/episodic");

export const getMemoryStats = () => getJSON<MemoryStats>("/memory/stats");

export type SemanticFact = {
  id: string;
  fact: string;
  category: string;
  entity: string;
  confidence: number | null;
  strength: number | null;
  last_accessed: string | null;
  timestamp: string | null;
  pinned: boolean;
};

export const getMemoryGraph = () => getJSON<any>("/memory/graph");
export const getMemoryFacts = (sessionId?: string) =>
  getJSON<SemanticFact[]>(
    sessionId ? `/memory/facts?session_id=${encodeURIComponent(sessionId)}` : "/memory/facts"
  );
export async function deleteMemoryFact(id: string): Promise<void> {
  const res = await authFetch(`/memory/facts/${id}`, { method: "DELETE" });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't forget that memory. Try again.");
}

// ---------------------------------------------------------------------------
// Belief revision  (task: a fact that stopped being true)
// ---------------------------------------------------------------------------

/** One version of a belief. `status` is "active" or "superseded". */
export type FactVersion = {
  id: string;
  fact: string;
  category: string | null;
  entity: string | null;
  confidence: number | null;
  status: string;
  created_at: string | null;
  timestamp: string | null;
  superseded_at: string | null;
  supersedes_id: string | null;
};

/** A change Ember noticed and acted on, awaiting the user's confirmation. */
export type Revision = { current: FactVersion; previous: FactVersion };

export const getRevisions = () => getJSON<Revision[]>("/memory/revisions");

/** Every belief that replaced an earlier one, newest first, reviewed or not. */
export type BeliefChange = Revision & { pending_review: boolean };
export const getBeliefChanges = (limit = 100) =>
  getJSON<BeliefChange[]>(`/memory/changes?limit=${limit}`);

/** Every version of one belief, oldest first. */
export const getFactHistory = (id: string) =>
  getJSON<FactVersion[]>(`/memory/facts/${encodeURIComponent(id)}/history`);

export type RevisionChoice = "keep_new" | "keep_old" | "both";

export const resolveRevision = (id: string, choice: RevisionChoice) =>
  postJSON<{ status: string; choice: string }>(
    `/memory/facts/${encodeURIComponent(id)}/resolve`,
    { choice }
  );

/** Memories quietly weakening — worth a deliberate keep/release. */
export const getFadingMemories = () => getJSON<SemanticFact[]>("/memory/fading");

/** A one-time reinforcement (resets the decay clock) — not a permanent pin. */
export const keepMemory = (id: string) =>
  postJSON<{ status: string }>(`/memory/facts/${id}/keep`, {});

/** Naive similarity-only retrieval vs. confidence+recency weighted re-ranking,
 * side by side — a comparison tool, not a statistical benchmark. */
export type LabResult = { content: string; score: number; confidence: number | null };
export const getMemoryLab = (q: string, topK = 5) =>
  getJSON<{ naive: LabResult[]; weighted: LabResult[] }>(
    `/memory/lab?q=${encodeURIComponent(q)}&top_k=${topK}`
  );

export type UserProfile = {
  preferred_language: string;
  asking_tone: string;
  user_style: string;
  last_updated: string | null;
};

export const getUserProfile = () => getJSON<UserProfile>("/dashboard/profile");


export const searchMemories = (q: string, topK = 5) =>
  getJSON<
    { id: string; memory_type: string; content: string; confidence: number }[]
  >(`/memory/search?q=${encodeURIComponent(q)}&top_k=${topK}`);

/** Correcting a semantic fact creates a new version superseding the old one,
 * so the memory's id changes — `id` in the response is where it now lives. */
export const correctMemory = (id: string, correction: string) =>
  postJSON<{ status: string; id: string }>(`/memory/${id}/correct`, { correction });

export const pinMemory = (id: string, pinned: boolean) =>
  postJSON<{ status: string; pinned: boolean }>(`/memory/facts/${id}/pin`, { pinned });

// ---------------------------------------------------------------------------
// Memory expiry  (task: forget this on a date)
// ---------------------------------------------------------------------------

/** Forget a memory on a date (ISO), or pass null to keep it. */
export const setMemoryExpiry = (id: string, expiresAt: string | null) =>
  sendJSON<ExpiryState>(`/memory/facts/${id}/expiry`, "PUT", { expires_at: expiresAt });

/** Whether Ember may bring a memory up on its own. */
export const setMemoryResurface = (id: string, noResurface: boolean) =>
  sendJSON<ExpiryState>(`/memory/facts/${id}/resurface`, "PUT", { no_resurface: noResurface });

// ---------------------------------------------------------------------------
// Proactive resurfacing  (task: the "I remembered this…" moment)
// ---------------------------------------------------------------------------
export type Resurfacing = {
  id: string;
  memory_id: string;
  memory_type: string;
  message: string;
  provenance: string;
  score: number;
  status: string;
  created_at: string | null;
};

export type ResurfacingReaction = "helpful" | "not_now" | "forget";

/** The current proactive nudge, or null when there's nothing worth surfacing. */
export const getPendingResurfacing = () =>
  getJSON<{ nudge: Resurfacing | null }>("/resurfacing/pending");

/** Record the user's response; reinforces or releases the source memory. */
export const reactToResurfacing = (id: string, reaction: ResurfacingReaction) =>
  postJSON<{ status: string }>(`/resurfacing/${id}/react`, { reaction });

// ---------------------------------------------------------------------------
// Weekly Reflection  (task: the digest that shows patterns across a week)
// ---------------------------------------------------------------------------
// ---------------------------------------------------------------------------
// Time travel  (task: what did you know about me back then?)
// ---------------------------------------------------------------------------
export type PastBelief = {
  id: string;
  fact: string;
  category: string | null;
  entity: string | null;
  confidence: number | null;
  learned_at: string | null;
  /** This belief no longer holds today. */
  since_revised: boolean;
};

export type MemorySnapshot = {
  as_of: string;
  count: number;
  current_count: number;
  changed_since: number;
  learned_since: number;
  facts: PastBelief[];
};

/** `date` is YYYY-MM-DD (or a full ISO timestamp). */
export const getMemoryAsOf = (date: string) =>
  getJSON<MemorySnapshot>(`/memory/as-of?date=${encodeURIComponent(date)}`);

// ---------------------------------------------------------------------------
// Open loops  (task: things you said you'd do)
// ---------------------------------------------------------------------------
export type OpenLoop = {
  id: string;
  description: string;
  due_hint: string | null;
  due_at: string | null;
  overdue: boolean;
  status: string;
  stated_at: string | null;
  session_id: string | null;
  resolved_at: string | null;
  /** An exact reminder (UTC ISO), and when it went out. */
  remind_at: string | null;
  reminded_at: string | null;
};

/** Outstanding commitments, most urgent first. */
export const getOpenLoops = () => getJSON<OpenLoop[]>("/loops");

export const resolveLoop = (id: string, status: "done" | "dropped") =>
  postJSON<{ status: string; resolution: string }>(`/loops/${encodeURIComponent(id)}/resolve`, {
    status,
  });

export type LoopStatusFilter = "open" | "done" | "dropped" | "closed";

/** Commitments by status: open ones most urgent first, closed ones newest first. */
export const getLoops = (status: LoopStatusFilter = "open") =>
  getJSON<OpenLoop[]>(`/loops?status=${status}`);

/** Throws with the backend's message, e.g. when a similar commitment is already open (409). */
async function sendLoop(path: string, method: "POST" | "PATCH", body: unknown): Promise<OpenLoop> {
  const res = await authFetch(path, {
    method,
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<OpenLoop>;
}

/** Add a commitment by hand. `due_at` is an ISO timestamp (UTC). */
export const createLoop = (description: string, due_at?: string | null) =>
  sendLoop("/loops", "POST", { description, due_at: due_at ?? null });

export type LoopUpdate = {
  description?: string;
  due_at?: string;
  clear_due?: boolean;
  reopen?: boolean;
  /** ISO timestamp: set or move the reminder. */
  remind_at?: string;
  clear_remind?: boolean;
};

/** Reword, reschedule (snooze), clear the date of, remind about, or reopen a commitment. */
export const updateLoop = (id: string, update: LoopUpdate) =>
  sendLoop(`/loops/${encodeURIComponent(id)}`, "PATCH", update);

/** The Spotify consent URL. Asked for with the normal auth header, so the
 * session token never goes into a URL; the OAuth state is a separate
 * ten-minute token minted by the backend. */
export const startSpotifyConnect = () => sendJSON<{ url: string }>("/auth/spotify/start", "POST");

// ---------------------------------------------------------------------------
// Daily brief  (task: what is worth a look today, in one call)
// ---------------------------------------------------------------------------
export type BriefFact = { id: string; fact: string; ends_at: string; hint: string | null; stated: boolean };

export type DailyBrief = {
  generated_at: string;
  birthdays: { key: string; name: string; date: string; days_until: number }[];
  decisions_due: Decision[];
  wellbeing: { checked_in_today: boolean; streak: number };
  local_date: string;
  commitments: {
    overdue: OpenLoop[];
    today: OpenLoop[];
    this_week: OpenLoop[];
    undated: OpenLoop[];
    undated_count: number;
    later_count: number;
    open_count: number;
    closed_this_week: number;
  };
  ending_soon: BriefFact[];
  ended_recently: BriefFact[];
  learned: { count: number; items: { id: string; fact: string; created_at: string | null }[] };
  review: { pending_changes: number; fading: number };
  reflection: { summary: string; created_at: string | null } | null;
  feed: { id: string; provider: string; summary: string; timestamp: string | null }[];
  last_chat: { id: string; title: string; updated_at: string | null } | null;
};

/** The brief for the user's local today (the browser's timezone is sent along). */
export const getBrief = () => getJSON<DailyBrief>(`/brief?tz=${new Date().getTimezoneOffset()}`);

/** JSON request with a method, throwing the backend's own message on failure. */
async function sendJSON<T>(path: string, method: "PUT" | "PATCH" | "POST" | "DELETE", body?: unknown): Promise<T> {
  const res = await authFetch(path, {
    method,
    headers: body === undefined ? undefined : { "Content-Type": "application/json" },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

// ---------------------------------------------------------------------------
// Privacy Center  (task: what Ember keeps, where it goes, what it must not learn)
// ---------------------------------------------------------------------------
export type PrivacySettings = {
  memory_paused: boolean;
  blocked_topics: string[];
  wellbeing_in_reflection: boolean;
  /** category -> days to keep memories in it */
  category_retention: Record<string, number>;
};

export type RetentionPreview = { covered: number; overdue: number; grace_hours: number };

export const getRetentionPreview = (category: string, days: number) =>
  getJSON<RetentionPreview>(
    `/privacy/retention-preview?category=${encodeURIComponent(category)}&days=${days}`
  );

export type PrivacySummary = {
  counts: {
    facts: number;
    past_versions: number;
    people: number;
    workflows: number;
    commitments: number;
    decisions: number;
    checkins: number;
    reviews: number;
    calendars: number;
    meeting_notes: number;
    chats: number;
    messages: number;
    files: number;
    integrations: number;
    api_keys: number;
  };
  oldest_memory: string | null;
  processing: { what: string; detail: string }[];
  settings: PrivacySettings;
};

export type TopicMatches = {
  facts: { id: string; text: string; status: string }[];
  workflows: { id: string; text: string }[];
  commitments: { id: string; text: string; status: string }[];
  notes: { id: string; text: string }[];
};

export const getPrivacy = () => getJSON<PrivacySummary>("/privacy");
export const savePrivacySettings = (update: Partial<PrivacySettings>) =>
  sendJSON<PrivacySettings>("/privacy/settings", "PUT", update);
export const getTopicMatches = (topic: string) =>
  getJSON<TopicMatches>(`/privacy/topic?q=${encodeURIComponent(topic)}`);
export const forgetTopic = (topic: string) =>
  sendJSON<{ facts: number; workflows: number; commitments: number; notes: number }>("/privacy/forget-topic", "POST", {
    topic,
  });

// ---------------------------------------------------------------------------
// People  (task: the others in the user's life, as Ember has heard about them)
// ---------------------------------------------------------------------------
export type PersonSummary = {
  key: string;
  name: string;
  relation: string | null;
  fact_count: number;
  facts_preview: string[];
  birthday: { month: number; day: number; next: string; days_until: number } | null;
  open_commitments: { id: string; description: string }[];
  last_mentioned: string | null;
  days_since_mentioned: number | null;
  drifting: boolean;
};

export type PersonDetail = PersonSummary & {
  facts: { id: string; fact: string; category: string; learned: string | null; session_id: string | null; pinned: boolean }[];
  mentions: { session_id: string; timestamp: string | null; text: string }[];
};

// ---------------------------------------------------------------------------
// Knowledge graph  (task: who and what the user's memories are about)
// ---------------------------------------------------------------------------
export type EntityKind = "person" | "place" | "org" | "project" | "thing" | "topic";

export type EntitySummary = {
  id: string;
  name: string;
  kind: EntityKind;
  aliases: string[];
  /** Current facts that mention it. */
  fact_count: number;
  updated_at: string | null;
};

export type EntityRelation = {
  id: string;
  /** e.g. "Sam Okafor manager of you" */
  text: string;
  predicate: string;
  /** id null means the user. */
  subject: { id: string | null; name: string };
  object: { id: string | null; name: string };
  fact_id: string;
  /** False once the fact behind it was superseded or expired. */
  current: boolean;
};

export type EntityDetail = {
  id: string;
  name: string;
  kind: EntityKind;
  key: string;
  aliases: string[];
  summary: string | null;
  facts: { id: string; fact: string; category: string; status: string; learned: string | null; valid_until: string | null }[];
  relations: EntityRelation[];
  commitments: { id: string; description: string; status: string }[];
  decisions: { id: string; title: string; status: string }[];
  events: { title: string; starts_at: string | null; key: string | null; upcoming: boolean }[];
  person: {
    relation?: string | null;
    birthday?: { next: string; days_until: number } | null;
    last_mentioned?: string | null;
    drifting?: boolean;
    mentions: { session_id: string; timestamp: string | null; text: string }[];
  } | null;
};

export type EntityGraph = {
  center: string;
  nodes: { id: string; name: string; kind: EntityKind }[];
  edges: { source: string; target: string; label: string; kind: "relation" | "co"; weight?: number }[];
};

export const getEntities = (q?: string, kind?: string) => {
  const p = new URLSearchParams();
  if (q) p.set("q", q);
  if (kind) p.set("kind", kind);
  return getJSON<EntitySummary[]>(`/entities${p.toString() ? `?${p}` : ""}`);
};
export const findEntity = (name: string) =>
  getJSON<{ id: string | null }>(`/entities/find?name=${encodeURIComponent(name)}`);
export const getEntity = (id: string) => getJSON<EntityDetail>(`/entities/${encodeURIComponent(id)}`);
export const getEntitySummary = (id: string) =>
  getJSON<{ summary: string | null }>(`/entities/${encodeURIComponent(id)}/summary`);
export const getEntityNeighbors = (id: string) => getJSON<EntityGraph>(`/entities/${encodeURIComponent(id)}/neighbors`);
export const updateEntity = (id: string, u: { name?: string; kind?: EntityKind; remove_alias?: string }) =>
  sendJSON<{ id: string; name: string; kind: EntityKind; aliases: string[] }>(`/entities/${encodeURIComponent(id)}`, "PATCH", u);
export const mergeEntity = (id: string, otherId: string) =>
  sendJSON<{ id: string; name: string; aliases: string[] }>(`/entities/${encodeURIComponent(id)}/merge`, "POST", {
    other_id: otherId,
  });
export const unlinkEntityFact = (id: string, factId: string) =>
  sendJSON<{ status: string }>(`/entities/${encodeURIComponent(id)}/facts/${encodeURIComponent(factId)}`, "DELETE");
export const deleteEntity = (id: string) => sendJSON<{ status: string }>(`/entities/${encodeURIComponent(id)}`, "DELETE");
export const scanEntities = () => sendJSON<{ scanned: number; remaining: number }>("/entities/scan", "POST");

export const getPeople = () => getJSON<{ people: PersonSummary[]; unclassified: number }>("/people");
export const getPerson = (key: string) => getJSON<PersonDetail>(`/people/${encodeURIComponent(key)}`);
export const scanPeople = () =>
  sendJSON<{ user: number; person: number; other: number }>("/people/scan", "POST");
export const renamePerson = (key: string, name: string) =>
  sendJSON<{ status: string; key: string }>(`/people/${encodeURIComponent(key)}`, "PATCH", { name });
export const forgetPerson = (key: string) =>
  sendJSON<{ status: string; deleted: number }>(`/people/${encodeURIComponent(key)}`, "DELETE");

export type WeeklyReflection = {
  id: string;
  week_start: string | null;
  week_end: string | null;
  summary: string;
  created_at: string | null;
};

export const getLatestReflection = () =>
  getJSON<{ reflection: WeeklyReflection | null }>("/reflection/latest");

export const generateReflection = () =>
  postJSON<{ reflection: WeeklyReflection | null }>("/reflection/generate", {});

// ---------------------------------------------------------------------------
// Chats  (task: manage conversation threads)
// ---------------------------------------------------------------------------
export const getChats = (projectId?: string) => 
  getJSON<ChatSummary[]>(projectId ? `/chats?project_id=${encodeURIComponent(projectId)}` : "/chats");
export const getChatHistory = (id: string) =>
  getJSON<ChatMessage[]>(`/chats/${id}`);

/**
 * Rewind a chat to before its last user message and get that message back,
 * to send again (with the same or another model).
 */
export const regenerateChat = (threadId: string) =>
  postJSON<{ message: string }>("/chat/regenerate", { thread_id: threadId });

/**
 * Rewind a chat to before the user's message number `userIndex` (0-based,
 * counting only the user's messages), so its edited text can be sent.
 */
export const rewindChatForEdit = (threadId: string, userIndex: number) =>
  postJSON<{ status: string }>("/chat/edit", { thread_id: threadId, user_index: userIndex });

export async function deleteChat(id: string): Promise<void> {
  const res = await authFetch(`/chats/${id}`, { method: "DELETE" });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't delete that chat. Try again.");
}

/** Render the given conversation to a PDF and return it as a downloadable blob. */
export async function exportChatPdf(
  title: string,
  messages: { role: string; content: string }[]
): Promise<Blob> {
  const res = await authFetch("/export/pdf", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ title, messages }),
  });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't make the PDF. Try again.");
  return res.blob();
}

// ---------------------------------------------------------------------------
// Projects
// ---------------------------------------------------------------------------
export const getProjects = () => getJSON<ProjectSummary[]>("/projects");
export const getProject = (id: string) => getJSON<ProjectSummary>(`/projects/${id}`);
export const createProject = (title: string, description: string = "") =>
  postJSON<{ id: string; title: string; description: string }>("/projects", { title, description });

export async function deleteProject(id: string): Promise<void> {
  const res = await authFetch(`/projects/${id}`, { method: "DELETE" });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't delete that project. Try again.");
}

// ---------------------------------------------------------------------------
// File uploads  (task: attach a PDF / Excel / CSV / image to a conversation)
// ---------------------------------------------------------------------------
export type UploadedAttachment = {
  id: string;
  filename: string;
  type: string;
  chars: number;
};

/** Upload a file, scoped to a conversation thread, for retrieval during chat. */
export async function uploadFile(
  file: File,
  sessionId: string
): Promise<UploadedAttachment> {
  const form = new FormData();
  form.append("file", file);
  form.append("session_id", sessionId);
  const res = await authFetch("/upload", { method: "POST", body: form });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't upload that file. Try again.");
  return res.json() as Promise<UploadedAttachment>;
}

// ---------------------------------------------------------------------------
// Chat streaming  (task: talk to Ember)
// ---------------------------------------------------------------------------
/** The picked model didn't answer, so another one did. */
export type ModelFallback = { requested: string; used: string; requested_label: string; used_label: string };

export type ChatStreamEvent =
  | { text: string }
  | { tool_start: string; tool_input?: unknown }
  | { tool_end: string }
  | { memory_used: UsedMemory[] }
  | { model_fallback: ModelFallback }
  | { done: true; tokens_in?: number; tokens_out?: number }
  | { error: string };

// ---------------------------------------------------------------------------
// Ember Code  (task: browse a coding session's sandboxed workspace)
// ---------------------------------------------------------------------------
export type WorkspaceEntry = { path: string; type: "file" | "dir"; size: number };

export const getWorkspaceFiles = (threadId: string) =>
  getJSON<WorkspaceEntry[]>(`/code/files?thread_id=${encodeURIComponent(threadId)}`);

export const getWorkspaceFile = (threadId: string, path: string) =>
  getJSON<{ path: string; content: string }>(
    `/code/file?thread_id=${encodeURIComponent(threadId)}&path=${encodeURIComponent(path)}`
  );

/** A model registry key. The list comes from the backend, so it isn't fixed here. */
export type ModelKey = string;

export type ModelInfo = {
  key: ModelKey;
  label: string;
  ability: string;
  description: string;
  kind: "chat" | "image";
  /** The model a new chat starts on, unless the user picked another. */
  default?: boolean;
  /** Last health check: false when the model isn't answering, null if unchecked. */
  available?: boolean | null;
  /** Who runs it, e.g. "NVIDIA NIM", "Groq", "Google". */
  provider?: string;
};

/** The models Ember can use, with each one's special ability (source of truth). */
export const getModels = () => getJSON<ModelInfo[]>("/models");

/** The model to start on: the user's saved choice while it is still offered
 * and answering, else the backend's default, else the first one listed. */
export function chooseModel(models: ModelInfo[], preferred?: string | null): ModelKey {
  if (preferred && models.some((m) => m.key === preferred && m.available !== false)) return preferred;
  return (models.find((m) => m.default) ?? models[0])?.key ?? "";
}

// ---------------------------------------------------------------------------
// Token usage  (task: how many tokens each model has generated)
// ---------------------------------------------------------------------------
export type TokenStat = { model: string; tokens_in: number; tokens_out: number };

/** Real per-model token totals, aggregated from the TokenUsage table. */
export const getTokenStats = () => getJSON<TokenStat[]>("/tokens/stats");

/**
 * Streams the assistant reply token-by-token from POST /chat/stream (SSE).
 * The browser EventSource can't POST, so we parse the SSE frames off fetch.
 */
export async function streamChat(
  params: {
    message: string;
    thread_id: string;
    model_key?: ModelKey;
    temporary?: boolean;
    project_id?: string;
    enable_web_search?: boolean;
    /** The message is being asked again: don't take its memories twice. */
    regenerate?: boolean;
  },
  onEvent: (e: ChatStreamEvent) => void,
  signal?: AbortSignal
): Promise<void> {
  const res = await authFetch("/chat/stream", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ model_key: "nemotron", ...params }),
    signal,
  });
  if (!res.ok) throw await errorFromResponse(res);
  if (!res.body) throw new EmberError(GENERIC_MESSAGE);

  const reader = res.body.getReader();
  const decoder = new TextDecoder();
  let buffer = "";

  while (true) {
    const { done, value } = await reader.read();
    if (done) break;
    buffer += decoder.decode(value, { stream: true });

    // SSE frames are separated by a blank line. sse-starlette emits CRLF
    // (\r\n\r\n); tolerate LF-only too. Splitting on "\n\n" alone would miss
    // \r\n\r\n and never yield a frame.
    const frames = buffer.split(/\r\n\r\n|\n\n/);
    buffer = frames.pop() ?? "";

    for (const frame of frames) {
      for (const line of frame.split("\n")) {
        const trimmed = line.trimStart();
        if (!trimmed.startsWith("data:")) continue;
        const payload = trimmed.slice(5).trim();
        if (!payload) continue;
        try {
          onEvent(JSON.parse(payload) as ChatStreamEvent);
        } catch {
          /* ignore keep-alive / non-JSON lines */
        }
      }
    }
  }
}

// ---------------------------------------------------------------------------
// Flower API
// ---------------------------------------------------------------------------
export type FlowerConnection = {
  provider: string;
  status: string;
  last_synced: string | null;
};

export type FlowerEvent = {
  id: string;
  provider: string;
  summary: string;
  timestamp: string | null;
};

export const getFlowerConnections = () => getJSON<FlowerConnection[]>("/flower/connections");
export const getFlowerFeed = () => getJSON<FlowerEvent[]>("/flower/feed");
export const forceSyncFlower = () => postJSON<{ status: string }>("/flower/sync", {});
export const connectFlowerService = (provider: string, token?: string) => postJSON<{ status: string; provider: string }>("/flower/connect", { provider, token });
export type NotionDashboardData = {
  status: string;
  error?: string;
  databases: { id: string; title: string; url: string; last_edited: string }[];
  recent_pages: { id: string; title: string; url: string; last_edited: string }[];
};

export const getNotionDashboardData = () => getJSON<NotionDashboardData>("/flower/notion/dashboard");

export type FlowerSettings = {
  allow_notifications: boolean;
  morning_window: boolean;
  afternoon_window: boolean;
  evening_window: boolean;
  delivery_method: string;
};

export const getFlowerSettings = () => getJSON<FlowerSettings>("/flower/settings");
export const updateFlowerSettings = (settings: FlowerSettings) =>
  postJSON<{ status: string }>("/flower/settings", settings);

export async function clearAmbientFeed(): Promise<void> {
  const res = await authFetch("/flower/feed", { method: "DELETE" });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't clear the feed. Try again.");
}

// ---------------------------------------------------------------------------
// Headless sign-in  (task: approve a terminal or editor from the browser)
// ---------------------------------------------------------------------------
export type CliAuthRequestInfo = {
  user_code: string;
  label: string | null;
  requested_at: string | null;
  status: "pending" | "approved" | "denied" | "claimed";
};

/** Details of a pending `ember login`, so the browser can say what's asking. */
export async function getCliAuthRequest(code: string): Promise<CliAuthRequestInfo> {
  const res = await authFetch(`/auth/cli/request?code=${encodeURIComponent(code)}`, { cache: "no-store" });
  if (res.status === 404) throw new EmberError("That code has expired or doesn't exist.", 404);
  if (!res.ok) throw await errorFromResponse(res, "Couldn't look up that code. Try again.");
  return res.json();
}

/**
 * Approve or deny a pending sign-in. The key is issued to whoever confirms
 * here, so this is the step that has to be a signed-in browser.
 */
export async function resolveCliAuthRequest(
  userCode: string,
  approve: boolean,
): Promise<{ status: string }> {
  const res = await authFetch("/auth/cli/resolve", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ user_code: userCode, approve }),
  });
  if (res.status === 404) throw new EmberError("That code has expired or doesn't exist.", 404);
  if (!res.ok) throw await errorFromResponse(res, "Couldn't complete that. Try again.");
  return res.json();
}

export type ApiKeyRecord = {
  id: string;
  prefix: string;
  label: string | null;
  created_at: string | null;
  last_used_at: string | null;
  /** null: full access (CLI, editor). "mcp" / "mcp_read": an AI tool over MCP. */
  scope?: string | null;
};

/** Every machine currently signed in. The keys themselves can't be shown again. */
export const getApiKeys = () => getJSON<ApiKeyRecord[]>("/auth/keys");

export type NewMcpKey = { key: string; label: string; scope: string; url: string };

/** A key for an AI tool to reach Ember's memory over MCP. Shown once. */
export async function createMcpKey(label: string, readOnly: boolean): Promise<NewMcpKey> {
  const res = await authFetch("/auth/keys/mcp", {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify({ label, read_only: readOnly }),
  });
  if (!res.ok) {
    throw await errorFromResponse(res, "Couldn't create the connection. Try again.");
  }
  return res.json();
}

export async function revokeApiKey(keyId: string): Promise<void> {
  const res = await authFetch(`/auth/keys/${keyId}`, { method: "DELETE" });
  if (!res.ok) throw await errorFromResponse(res, "Couldn't remove that connection. Try again.");
}

// ---------------------------------------------------------------------------
// Decision journal  (task: write decisions down, look back on them later)
// ---------------------------------------------------------------------------
export type DecisionRating = "better" | "as_expected" | "worse";

export type Decision = {
  id: string;
  title: string;
  context: string | null;
  options: string | null;
  expected: string | null;
  confidence: number | null;
  review_at: string | null;
  due: boolean;
  status: "open" | "reviewed";
  outcome: string | null;
  outcome_rating: DecisionRating | null;
  lesson: string | null;
  reviewed_at: string | null;
  created_at: string | null;
  remembered: boolean;
};

export type Calibration = {
  reviewed: number;
  outcomes: Record<DecisionRating, number>;
  bands: { band: string; label: string; count: number; went_well: number }[];
};

export type NewDecision = {
  title: string;
  context?: string;
  options?: string;
  expected?: string;
  confidence?: number;
  review_at?: string | null;
  remember?: boolean;
};

export const getDecisions = () => getJSON<{ decisions: Decision[]; calibration: Calibration }>("/decisions");
export const createDecision = (d: NewDecision) => sendJSON<Decision>("/decisions", "POST", d);
export const updateDecision = (id: string, d: Partial<NewDecision> & { clear_review?: boolean }) =>
  sendJSON<Decision>(`/decisions/${encodeURIComponent(id)}`, "PATCH", d);
export const reviewDecision = (
  id: string,
  r: { outcome?: string; rating: DecisionRating; lesson?: string; remember_lesson?: boolean }
) => sendJSON<Decision>(`/decisions/${encodeURIComponent(id)}/review`, "POST", r);
export const deleteDecision = (id: string) =>
  sendJSON<{ status: string }>(`/decisions/${encodeURIComponent(id)}`, "DELETE");

// ---------------------------------------------------------------------------
// Wellbeing  (task: a daily check-in, and the patterns in them)
// ---------------------------------------------------------------------------
export type Checkin = {
  day: string;
  mood: number | null;
  energy: number | null;
  stress: number | null;
  sleep_hours: number | null;
  tags: string[];
  note: string | null;
};

export type WeekSummary = {
  days: number;
  mood: number | null;
  energy: number | null;
  stress: number | null;
  sleep_hours: number | null;
};

export type WellbeingOverview = {
  today: string;
  checkins: Checkin[];
  insights: {
    this_week: WeekSummary;
    last_week: WeekSummary;
    streak: number;
    notes: { kind: string; text: string }[];
    low_run: number;
    support: boolean;
  };
  in_reflection: boolean;
};

/** The user's local date as YYYY-MM-DD. */
export function localDay(d = new Date()): string {
  const pad = (n: number) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

export const getWellbeing = (days = 30) =>
  getJSON<WellbeingOverview>(`/wellbeing?today=${localDay()}&days=${days}`);
export const saveCheckin = (c: Partial<Checkin> & { day: string }) =>
  sendJSON<Checkin>("/wellbeing/checkin", "PUT", c);
export const deleteCheckin = (day: string) =>
  sendJSON<{ status: string }>(`/wellbeing/checkin/${encodeURIComponent(day)}`, "DELETE");

// ---------------------------------------------------------------------------
// Reminders and notifications  (task: Ember speaks first about what's due)
// ---------------------------------------------------------------------------
export type PushDevice = { id: string; label: string; created_at: string | null; last_sent_at: string | null };

export type ReminderSettings = {
  enabled: boolean;
  digest_enabled: boolean;
  /** Local hour of the morning summary, 0-23. */
  digest_hour: number;
  timezone: string | null;
  /** The weekly review nudge: day 0 Monday .. 6 Sunday, local hour. */
  review_enabled: boolean;
  review_day: number;
  review_hour: number;
  /** Minutes before a meeting its brief goes out; 0 is off. */
  brief_lead_minutes: number;
  /** Ask "how did it go?" after meetings. */
  followup_enabled: boolean;
  push_available: boolean;
  devices: PushDevice[];
};

export type ReminderSettingsUpdate = Partial<
  Pick<
    ReminderSettings,
    | "enabled"
    | "digest_enabled"
    | "digest_hour"
    | "timezone"
    | "review_enabled"
    | "review_day"
    | "review_hour"
    | "brief_lead_minutes"
    | "followup_enabled"
  >
>;

export const getReminderSettings = () => getJSON<ReminderSettings>("/reminders/settings");
export const updateReminderSettings = (u: ReminderSettingsUpdate) =>
  sendJSON<ReminderSettings>("/reminders/settings", "PUT", u);

export const getPushKey = () => getJSON<{ public_key: string | null }>("/push/key");
export const savePushSubscription = (sub: { endpoint: string; keys: { p256dh: string; auth: string }; label?: string }) =>
  sendJSON<ReminderSettings>("/push/subscribe", "POST", sub);
export const removePushSubscription = (endpoint: string) =>
  sendJSON<ReminderSettings>("/push/unsubscribe", "POST", { endpoint });
export const removePushDevice = (id: string) =>
  sendJSON<ReminderSettings>(`/push/devices/${encodeURIComponent(id)}`, "DELETE");
export const sendTestNotification = () => sendJSON<{ pushed: number }>("/push/test", "POST");

export type AppNotification = {
  id: string;
  kind: "reminder" | "digest" | "test" | string;
  title: string;
  body: string;
  url: string | null;
  loop_id: string | null;
  created_at: string | null;
  read: boolean;
};

export const getNotifications = (limit = 30) =>
  getJSON<{ items: AppNotification[]; unread: number }>(`/notifications?limit=${limit}`);
/** Mark these read, or all of them when ids is left out. */
export const markNotificationsRead = (ids?: string[]) =>
  sendJSON<{ unread: number }>("/notifications/read", "POST", ids ? { ids } : {});

// ---------------------------------------------------------------------------
// Weekly review  (task: close out the week, point the next one)
// ---------------------------------------------------------------------------
export type ReviewIntention = {
  text: string;
  commit: boolean;
  loop_id: string | null;
  /** The commitment it became: open, done or dropped; null if none. */
  status?: string | null;
  loop?: OpenLoop | null;
};

export type WeeklyReviewNotes = {
  week_start: string;
  went_well: string;
  to_change: string;
  intentions: ReviewIntention[];
  completed_at: string | null;
  updated_at: string | null;
};

export type ReviewWellbeing = {
  checkins: number;
  mood: number | null;
  energy: number | null;
  stress: number | null;
  sleep_hours: number | null;
};

export type WeeklyReviewOverview = {
  week: { start: string; end: string; label: string; is_current: boolean; previous: string; next: string | null };
  timezone: string | null;
  stats: {
    commitments: { done: number; done_items: string[]; dropped: number; added: number; open: number; overdue: number };
    decisions: { made: number; looked_back: number };
    chats: { messages: number; conversations: number };
    memories: number;
    wellbeing: ReviewWellbeing;
    wellbeing_before: ReviewWellbeing;
  };
  review: WeeklyReviewNotes | null;
  last_week_intentions: ReviewIntention[];
  reflection: { summary: string; created_at: string } | null;
  to_clear: OpenLoop[];
  decisions_due: Decision[];
  /** The calendar for the week after the reviewed one. */
  coming_up: CalendarEventItem[];
  streak: number;
  history: { week_start: string; label: string; completed: boolean; intentions: number }[];
  reflection_written?: boolean;
};

export type WeeklyReviewUpdate = {
  week: string;
  went_well?: string;
  to_change?: string;
  intentions?: { text: string; commit: boolean }[];
  complete?: boolean;
};

export const getWeeklyReview = (week?: string) =>
  getJSON<WeeklyReviewOverview>(week ? `/review?week=${encodeURIComponent(week)}` : "/review");
export const saveWeeklyReview = (u: WeeklyReviewUpdate) => sendJSON<WeeklyReviewOverview>("/review", "PUT", u);
export const writeWeekReflection = (week: string) =>
  sendJSON<WeeklyReviewOverview>("/review/reflection", "POST", { week });

// ---------------------------------------------------------------------------
// Calendar  (task: the user's schedule in, commitments out, by iCal link)
// ---------------------------------------------------------------------------
export type CalendarFeedInfo = {
  id: string;
  label: string;
  host: string;
  last_synced_at: string | null;
  last_error: string | null;
  event_count: number;
};

export type CalendarEventItem = {
  id: string;
  title: string;
  location: string | null;
  all_day: boolean;
  /** The local day it's listed under, YYYY-MM-DD. */
  day: string;
  start_local: string;
  end_local: string;
  /** Local "HH:MM", or null for all-day. */
  time: string | null;
  calendar: string | null;
  /** Stable across calendar syncs; what a meeting brief is fetched by. */
  key: string | null;
  /** Names of the other people invited. */
  attendees: string[];
};

export type Agenda = { today: string; timezone: string | null; events: CalendarEventItem[]; feeds: number };

export const getCalendar = () => getJSON<{ feeds: CalendarFeedInfo[]; export_enabled: boolean }>("/calendar");
export const addCalendarFeed = (url: string, label?: string) =>
  sendJSON<CalendarFeedInfo>("/calendar/feeds", "POST", { url, label: label || null });
export const syncCalendarFeed = (id: string) =>
  sendJSON<CalendarFeedInfo>(`/calendar/feeds/${encodeURIComponent(id)}/sync`, "POST");
export const removeCalendarFeed = (id: string) =>
  sendJSON<{ status: string }>(`/calendar/feeds/${encodeURIComponent(id)}`, "DELETE");
export const getAgenda = (days = 1) => getJSON<Agenda>(`/calendar/agenda?days=${days}`);
// ---------------------------------------------------------------------------
// Meeting briefs  (task: what Ember knows about the people in a meeting)
// ---------------------------------------------------------------------------
export type BriefPerson = {
  /** The attendee's name as the calendar gives it, or the person's name in Ember. */
  name: string | null;
  /** The person's key in Ember (see /people), or null when not matched. */
  key: string | null;
  match: "name" | "first_name" | "title" | "ambiguous" | null;
  /** For "ambiguous": the people the name could be. */
  candidates: string[];
  relation?: string | null;
  last_mentioned?: string | null;
  days_since_mentioned?: number | null;
  facts?: string[];
  open_commitments?: { id: string; description: string }[];
  decisions?: { id: string; title: string }[];
  birthday?: { next: string; days_until: number } | null;
};

export type MeetingBrief = {
  key: string;
  event_id: string | null;
  title: string | null;
  location: string | null;
  all_day: boolean;
  starts_at: string | null;
  ends_at: string | null;
  start_local: string | null;
  end_local: string | null;
  time: string | null;
  ended: boolean;
  people: BriefPerson[];
  last_time: { date: string | null; note: string } | null;
  note: string | null;
  noted_at: string | null;
  summary: string | null;
};

export const getMeetingBrief = (key: string) =>
  getJSON<MeetingBrief>(`/calendar/briefs/${encodeURIComponent(key)}`);
export const saveMeetingNote = (key: string, note: string) =>
  sendJSON<{ key: string; title: string | null; note: string | null; noted_at: string | null }>(
    `/calendar/briefs/${encodeURIComponent(key)}/note`,
    "PUT",
    { note }
  );

// ---------------------------------------------------------------------------
// WhatsApp  (task: Ember on WhatsApp, through Meta's Cloud API)
// ---------------------------------------------------------------------------
export type WhatsAppStatus = {
  /** Whether this server has WhatsApp set up at all. */
  configured: boolean;
  /** Ember's WhatsApp number, e.g. "+15550001234". */
  number: string | null;
  /** Whether reminders can reach WhatsApp outside the 24-hour window. */
  templates: boolean;
  /** "tasks": memory, reminders, decisions and meetings only. */
  scope: "tasks" | "open";
  linked: {
    /** Masked number ("+91 ••••• 4471") or "@username"; never the full number. */
    label: string | null;
    linked_at: string | null;
    reminders_enabled: boolean;
    briefs_enabled: boolean;
    /** The user messaged in the last 24 hours, so Ember may write freely. */
    window_open: boolean;
    thread_id: string;
  } | null;
};

export type WhatsAppLinkCode = { code: string; message: string; wa_link: string | null; expires_at: string };

export const getWhatsApp = () => getJSON<WhatsAppStatus>("/channels/whatsapp");
export const createWhatsAppLinkCode = () => sendJSON<WhatsAppLinkCode>("/channels/whatsapp/link", "POST");
export const updateWhatsApp = (u: { reminders_enabled?: boolean; briefs_enabled?: boolean }) =>
  sendJSON<WhatsAppStatus>("/channels/whatsapp", "PUT", u);
export const unlinkWhatsApp = () => sendJSON<WhatsAppStatus>("/channels/whatsapp", "DELETE");

export const createCalendarExport = () => sendJSON<{ url: string }>("/calendar/export", "POST");
export const disableCalendarExport = () => sendJSON<{ status: string }>("/calendar/export", "DELETE");

// ---------------------------------------------------------------------------
// Forgot password  (no session: these run signed out)
// ---------------------------------------------------------------------------
async function publicPost<T>(path: string, body: unknown): Promise<T> {
  const res = await publicFetch(`${API_BASE}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json" },
    body: JSON.stringify(body),
  });
  if (!res.ok) throw await errorFromResponse(res);
  return res.json() as Promise<T>;
}

/** Ask for a reset link. The answer is the same whether or not the account exists. */
export const requestPasswordReset = (email: string) => publicPost<{ status: string }>("/auth/password/forgot", { email });
export const checkPasswordReset = (token: string) =>
  publicPost<{ valid: boolean; email?: string }>("/auth/password/check", { token });
export const resetPassword = (token: string, password: string) =>
  publicPost<{ status: string }>("/auth/password/reset", { token, password });
