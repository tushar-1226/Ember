import os
from typing import Annotated
from typing_extensions import TypedDict

from langgraph.graph import StateGraph, START, END
from langgraph.graph.message import add_messages
from langchain_openai import ChatOpenAI
from langchain_core.messages import SystemMessage
from langchain_core.runnables import RunnableConfig
from langgraph.prebuilt import ToolNode
from langchain_community.utilities import GoogleSerperAPIWrapper
from langchain_core.tools import Tool

# Setup Google Search tool using Serper API
_serper_key = os.getenv("SERPER_API_KEY", "")
tools = []

# --- URL Scraping Tool (always available) ---
def scrape_url(url: str) -> str:
    """Scrape and extract the main text content from a URL."""
    import requests
    from bs4 import BeautifulSoup
    try:
        headers = {'User-Agent': 'Mozilla/5.0 (compatible; EmberAI/1.0)'}
        resp = requests.get(url.strip(), headers=headers, timeout=10)
        resp.raise_for_status()
        soup = BeautifulSoup(resp.text, 'html.parser')
        # Remove scripts, styles, nav, footer
        for tag in soup(['script', 'style', 'nav', 'footer', 'header', 'aside']):
            tag.decompose()
        text = soup.get_text(separator='\n', strip=True)
        # Truncate to ~4000 chars to fit in context
        return text[:4000] if len(text) > 4000 else text
    except Exception as e:
        return f"Error scraping URL: {str(e)}"

scrape_tool = Tool(
    name="scrape_url",
    description="Scrape and extract text content from a given URL. Use this when the user shares a link or asks you to read a webpage.",
    func=scrape_url,
)
tools.append(scrape_tool)
print(" URL Scraping tool enabled")

def generate_image(prompt: str) -> str:
    """Generate an image based on a prompt. Use this when the user asks you to create or generate a picture or image."""
    import requests
    # Prefer a dedicated image key (the flux key is faster: ~8s vs ~60s).
    api_key = (os.getenv("FLUX_API_KEY") or os.getenv("flux_key")
               or os.getenv("NVIDIA_API_KEY") or os.getenv("NEMOTRON_API_KEY"))
    # NVIDIA serves hosted image models on the genai host (NOT /v1/images/generations).
    model = os.getenv("IMAGE_MODEL") or os.getenv("NVIDIA_MODEL", "black-forest-labs/flux.1-dev")
    if not api_key:
        return " Image generation is unavailable — no NVIDIA API key is configured."

    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "Accept": "application/json",
    }
    try:
        resp = requests.post(
            f"https://ai.api.nvidia.com/v1/genai/{model}",
            headers=headers,
            json={"prompt": prompt},
            timeout=150,  # cold starts can be slow; the flux key is usually ~8s
        )
        if resp.status_code == 200:
            data = resp.json()
            # FLUX/NVIDIA genai returns artifacts[].base64 (JPEG); tolerate OpenAI shape too.
            arts = data.get("artifacts") or []
            if arts and arts[0].get("base64"):
                return f"![Generated Image](data:image/jpeg;base64,{arts[0]['base64']})"
            if data.get("data") and data["data"][0].get("b64_json"):
                return f"![Generated Image](data:image/png;base64,{data['data'][0]['b64_json']})"
            return " The image service returned an unexpected response."

        return (
            f" Image generation failed (HTTP {resp.status_code}) for model `{model}`. "
            f"{str(resp.text)[:180]}"
        )
    except Exception as e:
        return f" Couldn't reach the image service: {e}"

image_tool = Tool(
    name="generate_image",
    description="Generate an image based on a text prompt. Output is returned as a markdown image string.",
    func=generate_image,
)
tools.append(image_tool)
print(" Image Generation tool enabled")

if _serper_key and _serper_key != "missing_key":
    search = GoogleSerperAPIWrapper(serper_api_key=_serper_key)

    def google_search(query: str) -> str:
        """Search Google for recent results."""
        try:
            return search.run(query)
        except Exception as e:
            # A bad/expired Serper key or a rate limit shouldn't kill the whole
            # chat turn — let the model carry on without search results.
            return f"Search unavailable right now ({e}). Answer from what you already know."

    search_tool = Tool(
        name="google_search",
        description="Search Google for recent results.",
        func=google_search,
    )
    tools.append(search_tool)
    print(" Google Search tool enabled")
else:
    print(" SERPER_API_KEY not set — web search disabled")

# --- Ember Code: filesystem + shell tools, scoped to a per-session workspace ---
from agent.coding_tools import CODING_TOOLS
tools.extend(CODING_TOOLS)
print(" Ember Code tools enabled (read/write/edit/list/run)")

from agent import client_tools as _client_tools
from langchain_core.tools import tool as _tool


@_tool
def set_reminder(what: str, when: str, config: RunnableConfig) -> str:
    """Remind the user of something at a time they chose. `what`: the thing to do, short and in the
    user's words, e.g. "Call Neha". `when`: the user's LOCAL date and time as YYYY-MM-DDTHH:MM. Only
    use it when the user asks to be reminded; if they gave no time, ask instead of guessing."""
    cfg = (config or {}).get("configurable", {}) or {}
    user_id = cfg.get("user_id")
    if not user_id:
        return "Reminders need a signed-in user."
    try:
        from agent.reminders import set_reminder_for
        return set_reminder_for(user_id, what, when, session_id=cfg.get("thread_id"))
    except Exception as e:
        print(f"  set_reminder failed: {type(e).__name__}: {e}")
        return "Couldn't save the reminder just now. Tell the user it wasn't set."


tools.append(set_reminder)


@_tool
async def meeting_brief(config: RunnableConfig) -> str:
    """Prepare the user for their next meeting: who is in it, what Ember knows about each person (facts,
    open commitments, decisions, when they last came up) and the user's note from last time. Use it when
    the user asks about their next or upcoming meeting, or for a brief before it."""
    cfg = (config or {}).get("configurable", {}) or {}
    user_id = cfg.get("user_id")
    if not user_id:
        return "Meeting briefs need a signed-in user."
    try:
        from agent import meeting_brief as mb
        key = mb.next_key(user_id)
        if not key:
            return "There is no meeting on the user's connected calendars in the coming week."
        brief = await mb.get_brief(user_id, key, with_summary=False)
        return mb.notes_text(brief) if brief else "Couldn't find that meeting."
    except Exception as e:
        print(f"  meeting_brief failed: {type(e).__name__}: {e}")
        return "Couldn't build the brief just now."


tools.append(meeting_brief)


@_tool
def log_decision(decision: str, why: str = "", review_in_days: int = 30, config: RunnableConfig = None) -> str:
    """Record a decision the user has made, in their Decision Journal, so they can look back on how it
    turned out. `decision`: what they decided, starting with a verb, e.g. "Take the Bangalore offer".
    `why`: their reasons, in their words, if they gave any. `review_in_days`: when to ask how it went
    (default 30). Only use it when the user says they decided something or asks you to log a decision;
    never for something they are still weighing."""
    cfg = (config or {}).get("configurable", {}) or {}
    user_id = cfg.get("user_id")
    if not user_id:
        return "Decisions need a signed-in user."
    try:
        from datetime import datetime as _dt, timedelta as _td
        from agent.decisions import create
        days = max(1, min(int(review_in_days or 30), 365))
        d = create(user_id, decision, context=why or None, review_at=_dt.utcnow() + _td(days=days))
        return f"Logged the decision \"{d['title']}\". Ember will ask how it went in {days} days."
    except ValueError as e:
        return str(e)
    except Exception as e:
        print(f"  log_decision failed: {type(e).__name__}: {e}")
        return "Couldn't log the decision just now. Tell the user it wasn't saved."


tools.append(log_decision)

# On WhatsApp (agent/whatsapp.py) Ember is a task assistant for the user's own
# life, not a general-purpose one: only these tools, no web, code or images.
WHATSAPP_TOOL_NAMES = {"set_reminder", "meeting_brief", "log_decision"}

SERVER_CODING_TOOL_NAMES = {t.name for t in CODING_TOOLS}
WEB_TOOL_NAMES = {"google_search", "scrape_url"}
REMINDER_TOOL_NAMES = {"set_reminder", "log_decision"}


def resolve_tools(config: RunnableConfig | None) -> list:
    """The tools available for one turn.

    Two things have to agree on this list: what gets bound to the model, and
    what the tools node can actually execute. Deriving both from here is the
    only way to keep them from drifting — telling the model a tool exists and
    then not being able to run it just invites a dead call.

    Ember Code's filesystem and shell tools come in two flavours. The web UI
    gets the server-side sandbox (agent/coding_tools.py). A connected terminal
    or editor gets the client-executed versions, which run in the user's real
    working directory via a bridge back over their connection.
    """
    cfg = (config or {}).get("configurable", {}) or {}

    if cfg.get("tool_host") == "client":
        bridge = _client_tools.get_bridge(cfg.get("tool_bridge_id"))
        if bridge is None:
            # The connection went away mid-turn. Carry on without file tools
            # rather than handing the model the sandbox it isn't pointed at.
            active = [t for t in tools if t.name not in SERVER_CODING_TOOL_NAMES]
        else:
            active = [t for t in tools if t.name not in SERVER_CODING_TOOL_NAMES]
            active = active + _client_tools.build_client_tools(bridge)
    else:
        active = list(tools)

    if not cfg.get("enable_web_search", True):
        active = [t for t in active if t.name not in WEB_TOOL_NAMES]

    # A temporary chat keeps nothing, and a time-travel answer is about the
    # past: neither may set a reminder.
    if cfg.get("temporary") or cfg.get("as_of") or not cfg.get("user_id"):
        active = [t for t in active if t.name not in REMINDER_TOOL_NAMES]
    # A brief is about the present, which a time-travel answer doesn't know.
    if cfg.get("as_of") or not cfg.get("user_id"):
        active = [t for t in active if t.name != "meeting_brief"]

    if cfg.get("channel") == "whatsapp":
        active = [t for t in active if t.name in WHATSAPP_TOOL_NAMES]

    return active


async def execute_tools(state: "State", config: RunnableConfig):
    """Tools node. Built per turn because the tool set depends on the caller."""
    active = resolve_tools(config)
    if not active:
        return {"messages": []}
    return await ToolNode(active).ainvoke(state, config)

class State(TypedDict):
    messages: Annotated[list, add_messages]

# Some NIM models (e.g. Mistral Medium) have high first-token latency — a trivial
# prompt can take ~10s, and a real answer far more. A short timeout guillotines
# valid-but-slow models and forces a needless fallback, so keep it generous.
LLM_TIMEOUT = float(os.getenv("LLM_TIMEOUT", "120"))
# The longest silence allowed between streamed bytes, the first one included.
# A model that is answering streams within seconds (reasoning models stream
# their thinking too); one that sends nothing for this long is stuck, and the
# reply falls back to another model instead of waiting out LLM_TIMEOUT.
LLM_SILENCE_TIMEOUT = float(os.getenv("LLM_SILENCE_TIMEOUT", "30"))


def _build_llm(spec: dict):
    """Instantiate a ChatOpenAI (NVIDIA NIM) tuned with a model's special settings."""
    import httpx

    return ChatOpenAI(
        model=spec["model"],
        api_key=spec["api_key"],
        base_url=spec["base_url"],
        temperature=spec["temperature"],
        top_p=spec["top_p"],
        streaming=True,
        timeout=httpx.Timeout(LLM_TIMEOUT, read=LLM_SILENCE_TIMEOUT, connect=15.0),
        max_retries=0,  # we handle fallback ourselves; don't silently retry a slow call
        extra_body=spec.get("extra_body", {}),
    )


def _own_settings(user_id) -> str:
    """The name and reply style the user set themselves (agent/onboarding.py)."""
    try:
        from agent.onboarding import prompt_block
        return prompt_block(user_id)
    except Exception as e:
        print(f"  User settings lookup failed (non-fatal): {e}")
        return ""


def _open_commitments(user_id, config) -> str:
    """What the user said they'd do. Left out when answering as of a past
    date: the list is today's, and would leak what was learned later."""
    if config.get("configurable", {}).get("as_of"):
        return ""
    try:
        from agent.open_loops import prompt_block
        return prompt_block(user_id)
    except Exception as e:
        print(f"  Open commitments lookup failed (non-fatal): {e}")
        return ""


def _weekly_priorities(user_id, config) -> str:
    """What the user set out to do this week (agent/weekly_review.py)."""
    if config.get("configurable", {}).get("as_of"):
        return ""
    try:
        from agent.weekly_review import prompt_block
        return prompt_block(user_id)
    except Exception as e:
        print(f"  Weekly priorities lookup failed (non-fatal): {e}")
        return ""


def _calendar(user_id, config) -> str:
    """The next seven days of the user's connected calendars."""
    if config.get("configurable", {}).get("as_of"):
        return ""
    try:
        from agent.calendar_feeds import prompt_block
        return prompt_block(user_id)
    except Exception as e:
        print(f"  Calendar lookup failed (non-fatal): {e}")
        return ""


def _local_time(user_id, config) -> str:
    """The user's own clock, for "remind me at 5" (agent/reminders.py)."""
    cfg = config.get("configurable", {}) or {}
    if cfg.get("as_of") or cfg.get("temporary"):
        return ""
    try:
        from agent.reminders import prompt_block
        return prompt_block(user_id)
    except Exception as e:
        print(f"  Local time lookup failed (non-fatal): {e}")
        return ""


def call_model(state: State, config: RunnableConfig):
    from agent.models import get_model, model_keys, DEFAULT_MODEL_KEY

    model_key = config.get("configurable", {}).get("model_key", DEFAULT_MODEL_KEY)
    spec = get_model(model_key)

    # Initialize the LLM using Nvidia NIM via the OpenAI-compatible ChatOpenAI class,
    # applying this model's tuned temperature / top_p / reasoning settings.
    llm = _build_llm(spec)

    # --- MEMORY RETRIEVAL (RAG) ---
    # Extract the latest user message to use as the search query
    memory_context = ""
    memories: list = []
    user_id = config.get("configurable", {}).get("user_id")
    try:
        user_messages = [m for m in state["messages"] if m.type == "human"]
        if user_messages and user_id:
            latest_query = user_messages[-1].content
            if isinstance(latest_query, str) and len(latest_query) > 5:
                from agent.memory import MemoryStore
                as_of = config.get("configurable", {}).get("as_of")
                # Weighted (similarity + confidence + recency with validity
                # windows): at or above plain vector search on every metric of
                # the retrieval eval, main and held-out (backend/evals/retrieval).
                memories = MemoryStore.search_memories_weighted(
                    latest_query, user_id=user_id, top_k=5, as_of=as_of,
                    # Knowledge-graph expansion (agent/entities.py). Off by
                    # default: on the retrieval eval (2026-12-25) it gained a
                    # fact on the held-out set (recall@5 0.583 -> 0.611) but
                    # lost hit@1 on the main set (0.872 -> 0.851), by merging
                    # Kestrel the service with the kestrel bird.
                    graph=os.getenv("GRAPH_RETRIEVAL", "off").lower() == "on",
                )
                if memories and not as_of:
                    # Used for an answer, so not fading (agent/cleanup.py).
                    MemoryStore.mark_used(user_id, [m["memory_id"] for m in memories if m["memory_type"] == "semantic"])
                if memories:
                    memory_lines = []
                    for i, mem in enumerate(memories, 1):
                        label = "Semantic" if mem["memory_type"] == "semantic" else "Procedural"
                        conf = f"{mem['confidence']:.0%}" if mem.get("confidence") else "N/A"
                        memory_lines.append(f"  {i}. [{label}] {mem['content']} (confidence: {conf})")
                    memory_context = (
                        "\n\n--- RELEVANT MEMORIES ABOUT THIS USER ---\n"
                        + "\n".join(memory_lines)
                        + "\n--- END MEMORIES ---\n"
                        + "Use these memories to personalize your response when relevant. "
                        + "Do not mention the memory system to the user unless asked.\n"
                    )
                    if as_of:
                        # Time travel: the retrieval above already excluded
                        # anything learned later, but the model still needs to
                        # know not to speak as if it knows the present.
                        memory_context += (
                            f"IMPORTANT: You are answering as you stood on {as_of.strftime('%B %d, %Y')}. "
                            "These are the only things you knew about the user at that point. "
                            "Do not claim knowledge of anything after that date. If asked about "
                            "something you only learned later, say you don't know it yet.\n"
                        )
    except Exception as e:
        print(f"  Memory retrieval failed (non-fatal): {e}")
    
    # Resolve the turn's tools up front so the tool descriptions below and the
    # actual binding agree on what's available — telling the model a disabled
    # tool exists just invites it to call it anyway and get a dead result.
    active_tools = resolve_tools(config)
    active_names = {t.name for t in active_tools}
    enable_web_search = "google_search" in active_names
    web_tools_line = (
        "You have access to tools: web search (google_search), URL scraping (scrape_url), and image generation (generate_image). "
        "If the user asks for current events or facts you're unsure about, use google_search. "
        "If the user shares a URL or asks you to read a webpage, use scrape_url. "
        if enable_web_search else
        "You have access to image generation (generate_image). Web search and URL scraping are turned off for this message — "
        "answer from what you already know instead of claiming to search or browse. "
    )

    # Ember Code reads differently depending on where its tools run. In the web
    # UI they act on a throwaway server-side sandbox; in a terminal or editor
    # they act on the user's actual checkout, where a careless overwrite is real
    # work lost. The model needs to know which of those it is in.
    if config.get("configurable", {}).get("tool_host") == "client":
        coding_tools_line = (
            "For coding tasks you are working directly in the user's real project directory on their "
            "own machine, with these tools: list_dir, read_file, grep, glob, write_file, edit_file, and run_command. "
            "This is live work, not a scratch sandbox: never overwrite or delete something you have not read. "
            "Use grep and glob to locate code, and read_file before every edit. "
            "Prefer edit_file, matching the existing text exactly; reserve write_file for new files or a "
            "deliberate full rewrite. Use run_command for tests, builds, linters, and git. "
            "The user approves file changes and commands before they run, so make each one purposeful and "
            "explain anything surprising. All paths are relative to the project root. "
        )
    else:
        coding_tools_line = (
            "For coding tasks you have a sandboxed project workspace and these tools: list_dir, read_file, write_file, edit_file, and run_command. "
            "Always list_dir and read_file to understand the current state before writing or editing. "
            "Use edit_file for small changes (match the existing text exactly) and write_file to create files or fully replace them. "
            "Use run_command to run or test code. All paths are relative to the workspace root; you cannot access files outside it. "
        )

    channel = config.get("configurable", {}).get("channel")
    if channel == "whatsapp":
        from agent.whatsapp import prompt_line
        web_tools_line, coding_tools_line, image_line = "", prompt_line(), ""
    else:
        image_line = ("If the user asks to generate, create, or draw an image/picture, use generate_image and output "
                      "the resulting markdown exactly as returned by the tool. ")

    # We prepend a system message instructing the agent on its persona
    system_msg = SystemMessage(
        content="You are Ember AI, an advanced agentic AI system with a multi-layer memory architecture. "
                "You assist the user with tasks and can draw on episodic, semantic, and procedural memories. "
                + web_tools_line
                + image_line
                + coding_tools_line +
                "If the user has uploaded files, their content will be provided in the conversation context. "
                "When writing code, use markdown code blocks with the language specified. "
                "Be helpful, concise, and accurate. "
                "NEVER use emojis, emoticons, or decorative Unicode symbols anywhere in your output — "
                "not in prose, headings, bullet points, tables, code, code comments, or example/terminal output. "
                "Use plain text only. This applies even if the user's files or prior messages contain emojis. "
                + (spec.get("persona_hint") or "")
                + _own_settings(user_id)
                + _open_commitments(user_id, config)
                + _weekly_priorities(user_id, config)
                + _calendar(user_id, config)
                + _local_time(user_id, config)
                + memory_context
    )

    messages = [system_msg] + state["messages"]

    # Bind the tools to the LLM so it knows they are available
    llm_with_tools = llm.bind_tools(active_tools)

    from agent import model_health

    fallback_note = None
    try:
        if model_health.is_down(model_key):
            # Known not to be answering: don't make the user wait to find out again.
            raise RuntimeError(f"'{model_key}' failed its last health check")
        response = llm_with_tools.invoke(messages)
    except Exception as e:
        if "timed out" in str(e).lower() or "timeout" in type(e).__name__.lower():
            model_health.record(model_key, False, error=f"chat timed out: {str(e)[:80]}")
        elif "429" in str(e) or "ratelimit" in type(e).__name__.lower():
            # A free tier's daily quota is spent: skip it until the next check.
            model_health.record(model_key, False, error=f"rate limited: {str(e)[:80]}")
        # A model that's down/overloaded/EOL'd shouldn't break the chat —
        # fall back to a *different* model so the user still gets a reply.
        # NIM model availability has repeatedly shifted within a single day
        # (a whole publisher's model family has gone EOL in one pass before),
        # so a single hardcoded fallback target can itself already be dead —
        # walk every other registered model instead of guessing one.
        last_error = e
        response = None
        tried = [model_key]
        candidates = [k for k in model_keys(fallback_only=True) if k != model_key]
        # Try the configured default first (usually the most reliable), then
        # whatever's left, so behavior stays predictable in the common case.
        # Models known not to be answering go last rather than first.
        candidates.sort(key=lambda k: (model_health.is_down(k), k != DEFAULT_MODEL_KEY))
        for fallback_key in candidates:
            try:
                print(f"  Model '{tried[-1]}' failed ({last_error}); trying '{fallback_key}'.")
                fallback = get_model(fallback_key)
                response = _build_llm(fallback).bind_tools(active_tools).invoke(messages)
                fallback_note = {"requested": model_key, "used": fallback_key}
                break
            except Exception as fallback_error:
                last_error = fallback_error
                tried.append(fallback_key)
        if response is None:
            print(f"  All models failed (tried {tried}); giving up on this reply.")
            raise last_error

    # Carry the retrieved memories along on the response so `/chat/stream`
    # can surface "why I know this" provenance chips without redoing the
    # search — response_metadata is a plain dict already on every BaseMessage.
    if memories:
        response.response_metadata["used_memories"] = memories
    # Say so when the reply came from a different model than the one picked.
    if fallback_note:
        from agent.models import _REGISTRY
        fallback_note["requested_label"] = _REGISTRY.get(fallback_note["requested"], {}).get("label", fallback_note["requested"])
        fallback_note["used_label"] = _REGISTRY.get(fallback_note["used"], {}).get("label", fallback_note["used"])
        response.response_metadata["model_fallback"] = fallback_note

    return {"messages": [response]}

def should_continue(state: State):
    messages = state["messages"]
    if not messages:
        return END
    last_message = messages[-1]
    # If the LLM makes a tool call and we have tools, route to tools node
    if tools and hasattr(last_message, 'tool_calls') and last_message.tool_calls:
        return "tools"
    # Otherwise, stop
    return END

# Build the LangGraph
workflow = StateGraph(State)

# Add the nodes
workflow.add_node("agent", call_model)

# Define edges
workflow.add_edge(START, "agent")

if tools:
    workflow.add_node("tools", execute_tools)
    workflow.add_conditional_edges(
        "agent",
        should_continue,
        {"tools": "tools", END: END}
    )
    workflow.add_edge("tools", "agent")
else:
    workflow.add_edge("agent", END)

# Export the workflow to be compiled with checkpointer in main.py

