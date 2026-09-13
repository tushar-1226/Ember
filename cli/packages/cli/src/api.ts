/**
 * The parts of Ember that aren't a conversation.
 *
 * The turn itself goes over the WebSocket in @ember-ai/core. These are the
 * side queries a terminal session needs: which models exist, what the user
 * said they'd do and hasn't, and what Ember wants to raise with them.
 *
 * Every one of them degrades to nothing rather than throwing. A slash command
 * that can't reach the backend should say so in one line, not end the session.
 */

export type ModelInfo = {
  key: string;
  label: string;
  ability: string;
  description: string;
  kind: string;
};

export type OpenLoop = {
  id: string;
  description: string;
  due_hint: string | null;
  due_at: string | null;
  overdue: boolean;
  stated_at: string | null;
};

export type Nudge = {
  id: string;
  content: string;
} | null;

/** How a nudge landed. See agent/resurfacing.py — each one moves the memory. */
export type Reaction = "helpful" | "not_now" | "forget";

export type Memory = {
  memory_id: string;
  memory_type: string;
  content: string;
  confidence: number;
  similarity: number;
};

export type Thread = {
  id: string;
  title: string;
  updated_at: string;
};

/**
 * The belief set as it stood on a past date. Possible only because revisions
 * supersede rather than overwrite, so `changed_since` is the interesting
 * number: how much of what Ember thought then has since turned out otherwise.
 */
export type AsOfBeliefs = {
  as_of: string;
  count: number;
  current_count: number;
  changed_since: number;
  learned_since: number;
  facts: { id: string; fact: string; category: string; since_revised: boolean }[];
};

export class Api {
  constructor(
    private readonly apiUrl: string,
    private readonly apiKey: string,
  ) {}

  private async get<T>(path: string): Promise<T | null> {
    try {
      const response = await fetch(`${this.apiUrl}${path}`, {
        headers: { Authorization: `Bearer ${this.apiKey}` },
      });
      if (!response.ok) return null;
      return (await response.json()) as T;
    } catch {
      return null;
    }
  }

  private async post<T>(path: string, body: unknown): Promise<T | null> {
    try {
      const response = await fetch(`${this.apiUrl}${path}`, {
        method: "POST",
        headers: {
          Authorization: `Bearer ${this.apiKey}`,
          "Content-Type": "application/json",
        },
        body: JSON.stringify(body),
      });
      if (!response.ok) return null;
      return (await response.json()) as T;
    } catch {
      return null;
    }
  }

  models(): Promise<ModelInfo[] | null> {
    return this.get<ModelInfo[]>("/models");
  }

  openLoops(): Promise<OpenLoop[] | null> {
    return this.get<OpenLoop[]>("/loops");
  }

  async pendingNudge(): Promise<Nudge> {
    const body = await this.get<{ nudge: Nudge }>("/resurfacing/pending");
    return body?.nudge ?? null;
  }

  /** Semantic search across everything Ember has learned about this user. */
  searchMemories(query: string, topK = 8): Promise<Memory[] | null> {
    return this.get<Memory[]>(`/memory/search?q=${encodeURIComponent(query)}&top_k=${topK}`);
  }

  /** What Ember believed on a past date, rather than today. */
  beliefsAsOf(date: string): Promise<AsOfBeliefs | null> {
    return this.get<AsOfBeliefs>(`/memory/as-of?date=${encodeURIComponent(date)}`);
  }

  threads(): Promise<Thread[] | null> {
    return this.get<Thread[]>("/chats");
  }

  resolveLoop(id: string, status: "done" | "dropped"): Promise<unknown | null> {
    return this.post(`/loops/${encodeURIComponent(id)}/resolve`, { status });
  }

  reactToNudge(id: string, reaction: Reaction): Promise<unknown | null> {
    return this.post(`/resurfacing/${encodeURIComponent(id)}/react`, { reaction });
  }
}
