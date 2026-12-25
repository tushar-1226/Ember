import os
from typing import List, Optional
from pydantic import BaseModel, Field
from langchain_core.messages import SystemMessage, HumanMessage
from agent.memory import MemoryStore, DURABILITY_RUBRIC, VALIDITY_RUBRIC
from agent.expiry import FORGET_RUBRIC, resolve_forget_after
from agent.entities import GRAPH_RUBRIC

class SemanticExtraction(BaseModel):
    fact: str = Field(description="The extracted fact or user preference.")
    category: str = Field(description="Category of the fact (e.g., 'preference', 'personal', 'environment').")
    entity: str = Field(description="Who or what the fact is about: 'User' for the user; another person's name as the user calls them ('Riya', 'Mom'); else the thing's name.")
    entity_type: str = Field(description="'user', 'person' or 'other'.", default="")
    durability: str = Field(description="How long the fact stays true: 'stable', 'slow' or 'transient'.", default="")
    valid_until_hint: str = Field(description="For a transient fact, the user's words for when it stops being true.", default="")
    forget_after_hint: str = Field(description="The user's words for when Ember should forget this fact, only if they asked.", default="")
    mentions: List[dict] = Field(description="People, places, orgs, projects, things or topics the fact names.", default_factory=list)
    relation: Optional[dict] = Field(description="The fact as one (subject, predicate, object) triple, if it links two.", default=None)

class ProceduralExtraction(BaseModel):
    name: str = Field(description="Name of the workflow or process.")
    description: str = Field(description="A brief description of what the workflow accomplishes.")
    steps: List[str] = Field(description="A sequential list of steps in the workflow.")

class UserProfileExtraction(BaseModel):
    preferred_language: str = Field(description="The primary language the user prefers.", default="English")
    asking_tone: str = Field(description="The user's typical tone (e.g., 'direct', 'polite', 'casual', 'formal').", default="direct")
    user_style: str = Field(description="The user's query style (e.g., 'concise', 'detailed', 'code-heavy').", default="concise")

class CommitmentExtraction(BaseModel):
    description: str = Field(description="The thing the user said they would do.")
    due_hint: str = Field(description="When they said they'd do it, in their own words. Empty if unstated.", default="")

class MemoryExtractionResult(BaseModel):
    semantic_facts: List[SemanticExtraction] = Field(description="List of extracted semantic facts.", default_factory=list)
    procedural_workflows: List[ProceduralExtraction] = Field(description="List of extracted procedural workflows.", default_factory=list)
    commitments: List[CommitmentExtraction] = Field(description="Things the user said they intend to do.", default_factory=list)
    user_profile: UserProfileExtraction = Field(description="Assessment of the user's conversational profile.", default_factory=UserProfileExtraction)

ENTITY_RUBRIC = (
    "For each semantic fact, entity is who or what it is about: \"User\" when it is about the user; "
    "for another person, their name as the user refers to them ('Riya', 'Mom', 'my manager Arjun' -> 'Arjun'), "
    "including facts about their relationship to the user ('Riya is the user's sister' -> 'Riya'); otherwise the "
    "name of the place, project, pet or thing. entity_type is \"user\", \"person\" or \"other\" to match."
)

ENTITY_TYPES = {"user", "person", "other"}


async def extract_memories_background(message: str, user_id: str, thread_id: str = None,
                                      learned_via: str = None, update_profile: bool = True,
                                      raise_errors: bool = False):
    """
    Background task to extract memories from a user message and store them in the database.
    `thread_id` (the chat session this message came from) is stashed on each
    extracted fact/workflow so the frontend can ask "what got noticed from
    *this* conversation" instead of guessing from timestamps.

    Honors the user's privacy settings (agent/privacy.py): nothing is learned
    while memory is paused, and nothing mentioning a blocked topic is stored,
    whatever the model returns.

    Returns what was stored: {"facts": [...], "commitments": [...],
    "workflows": [...], "paused": bool}. `learned_via` marks facts that came
    from outside Ember's chat (the MCP server); such text was written by
    another program, so `update_profile=False` keeps it from rewriting the
    user's tone and style. With `raise_errors`, a failure propagates instead
    of being logged, for callers that report it.
    """
    stored = {"facts": [], "commitments": [], "workflows": [], "closed": [], "paused": False}
    try:
        from agent.privacy import get_settings, mentions
        privacy = get_settings(user_id)
        if privacy["memory_paused"]:
            stored["paused"] = True
            return stored
        blocked = privacy["blocked_topics"]

        from agent.models import background_llm
        llm = background_llm(temperature=0.0)
        privacy_rule = (
            " The user has asked you never to remember anything about these topics; extract nothing that "
            "mentions them: " + "; ".join(blocked) + "." if blocked else ""
        )
        
        system_msg = SystemMessage(
            content=(
                "You are a memory extraction assistant. Analyze the user's message and extract "
                "any new semantic facts (e.g., user preferences, explicit facts) or procedural workflows "
                "(step-by-step instructions the user wants you to learn). Also, assess the user's conversational profile (tone, style, language). "
                "Only extract information that is explicitly stated as a fact or rule. "
                "Also extract COMMITMENTS: things the user says they themselves intend to do. "
                "A commitment must be the user's own stated intention, in the first person, about a "
                "specific action they will take ('I'll email Sam on Friday', 'I need to finish the deck this week'). "
                "The following are NOT commitments and must be left out: questions; hypotheticals and "
                "conditionals ('I might', 'if I ever'); anything they are asking YOU to do; things they "
                "already did; general wishes or values with no action ('I want to be healthier'); and "
                "anything a third party is doing. When unsure, leave it out — a missed commitment costs "
                "nothing, an invented one is an unwanted reminder. "
                "For due_hint, copy the user's own timing words ('Friday', 'this week', 'tomorrow'); use \"\" if they gave none. "
                "For each semantic fact, " + DURABILITY_RUBRIC + " " + VALIDITY_RUBRIC + " " + FORGET_RUBRIC + " " + ENTITY_RUBRIC + " " + GRAPH_RUBRIC + privacy_rule + " "
                "Output ONLY a valid JSON object matching this schema exactly (do not wrap in markdown): "
                '{"semantic_facts": [{"fact": "str", "category": "str", "entity": "str", "entity_type": "user|person|other", "durability": "stable|slow|transient", "valid_until_hint": "str", "forget_after_hint": "str", "mentions": [{"name": "str", "kind": "person|place|org|project|thing|topic"}], "relation": {"subject": "str", "predicate": "str", "object": "str"} or null}], "procedural_workflows": [{"name": "str", "description": "str", "steps": ["str"]}], "commitments": [{"description": "str", "due_hint": "str"}], "user_profile": {"preferred_language": "str", "asking_tone": "str", "user_style": "str"}}'
            )
        )
        
        response = await llm.ainvoke([system_msg, HumanMessage(content=message)])
        raw_output = response.content.strip()
        
        # Clean markdown if present
        if raw_output.startswith("```json"):
            raw_output = raw_output[7:]
        if raw_output.startswith("```"):
            raw_output = raw_output[3:]
        if raw_output.endswith("```"):
            raw_output = raw_output[:-3]
            
        import json
        data = json.loads(raw_output.strip())
        result = MemoryExtractionResult(**data)

        # Belt and braces: drop anything that still mentions a blocked topic.
        if blocked:
            result.semantic_facts = [
                f for f in result.semantic_facts if not mentions(f"{f.fact} {f.entity}", blocked)
            ]
            for f in result.semantic_facts:
                f.mentions = [m for m in f.mentions if isinstance(m, dict) and not mentions(str(m.get("name", "")), blocked)]
                if isinstance(f.relation, dict) and mentions(" ".join(str(v) for v in f.relation.values()), blocked):
                    f.relation = None
            result.procedural_workflows = [
                w for w in result.procedural_workflows
                if not mentions(" ".join([w.name, w.description, *w.steps]), blocked)
            ]
            result.commitments = [c for c in result.commitments if not mentions(c.description, blocked)]
        
        newly_learned = []
        for fact in result.semantic_facts:
            # "Forget this in a month": only trusted when the message itself
            # asks to forget, since the deletion can't be undone (agent/expiry.py).
            forget_at = resolve_forget_after(fact.forget_after_hint, message)
            fact_id = MemoryStore.add_semantic(
                fact.fact, fact.category, fact.entity, user_id=user_id, session_id=thread_id,
                durability=fact.durability, valid_until_hint=fact.valid_until_hint,
                entity_type=fact.entity_type.lower() if fact.entity_type.lower() in ENTITY_TYPES else None,
                learned_via=learned_via,
                expires_at=forget_at, expiry_source=("mcp" if learned_via else "chat") if forget_at else None,
            )
            stored["facts"].append({"id": fact_id, "fact": fact.fact, "entity": fact.entity, "new": bool(fact_id),
                                    "expires_at": forget_at.isoformat() if forget_at else None})
            # None means it was a duplicate we just reinforced — a fact can't
            # contradict itself, so there is nothing to review.
            if fact_id:
                newly_learned.append({"id": fact_id, "fact": fact.fact, "entity": fact.entity})
                # The knowledge graph (agent/entities.py): who and what it names.
                from agent.entities import ingest
                ingest(user_id, fact_id, fact.mentions, fact.relation)
        for workflow in result.procedural_workflows:
            MemoryStore.add_procedural(workflow.name, workflow.description, workflow.steps, user_id=user_id, session_id=thread_id)
            stored["workflows"].append({"name": workflow.name})

        # Open loops: record new commitments, and close any this message reports
        # finishing. Both are best-effort — never at the cost of the message.
        try:
            from agent.open_loops import add_open_loop, detect_closure
            for c in result.commitments:
                loop_id = add_open_loop(
                    c.description, user_id=user_id, session_id=thread_id,
                    due_hint=(c.due_hint or "").strip() or None,
                )
                stored["commitments"].append({"id": loop_id, "description": c.description,
                                              "due_hint": (c.due_hint or "").strip() or None})
            stored["closed"] = await detect_closure(message, user_id) or []
        except Exception as e:
            print(f"Open loop pass failed: {e}")

        # Belief revision: does anything new contradict what we already believed?
        # Runs after storage so a failure here can never cost us the fact itself.
        if newly_learned:
            try:
                from agent.contradiction import review_new_facts
                await review_new_facts(newly_learned, user_id)
            except Exception as e:
                print(f"Belief revision pass failed: {e}")

        if not update_profile:
            return stored

        # Update user profile
        from database import SessionLocal, UserProfile
        from datetime import datetime
        with SessionLocal() as db:
            profile = db.query(UserProfile).filter(UserProfile.id == user_id).first()
            if not profile:
                profile = UserProfile(id=user_id)
                db.add(profile)
            
            profile.preferred_language = result.user_profile.preferred_language
            profile.asking_tone = result.user_profile.asking_tone
            profile.user_style = result.user_profile.user_style
            profile.last_updated = datetime.utcnow()
            db.commit()
        return stored

    except Exception as e:
        if raise_errors:
            raise
        print(f"Background memory extraction failed: {e}")
        return stored
