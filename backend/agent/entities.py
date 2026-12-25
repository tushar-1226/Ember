"""
The knowledge graph: who and what the user's memories are about, and how
they connect.

  Entity      a person, place, org(anisation), project, thing or topic, with
              a name, a normalised key and aliases (other keys for the same one)
  FactEntity  a fact mentions an entity (many to many)
  Relation    (subject)-[predicate]->(object), read from one fact. The user
              is not an entity: an end that is the user is None. A relation
              holds while its fact does (not superseded, not expired, inside
              its validity window), so it has no dates of its own.

Where they come from. The extractor (agent/extractor.py) asks, in the same
call that pulls out each fact, for the entities it mentions and the fact as
one triple (GRAPH_RUBRIC). Facts stored before that get two passes: a free
one that links each fact to the entity it was already filed under
(`ensure`), and `scan`, which sends unread facts to the background model in
batches and can be stopped and run again where it left off.

Resolution, in order: the same key or an alias; for people, a first name
that only one person has ("Rahul" and "Rahul Mehta" are one); otherwise a
new entity. Nothing is merged on a guess beyond that: the user merges two
entities, renames, changes a kind, drops an alias or unlinks a fact on the
entity page.

Retrieval (`graph_fact_ids`). A question that names an entity, or names a
relation the user has ("my manager", "my sister"), brings in the facts about
the entities it reaches, one hop away, which is what two-step questions
("which city does my manager live in?") need. agent/memory.py scores those
facts like any other candidate, plus GRAPH_BONUS.

Forgetting. agent/expiry.py forget_facts removes a forgotten fact's links and
relations, clears the summaries of the entities it touched, and deletes an
entity no remaining fact mentions: its name alone is a trace.
"""

import asyncio
import hashlib
import json
import re
from datetime import datetime
from typing import Any, Dict, Iterable, List, Optional, Tuple

import database
from database import Entity, FactEntity, Relation, SemanticFact, active_facts_clause
from ids import new_id

KINDS = ("person", "place", "org", "project", "thing", "topic")
SCAN_BATCH = 15
SUMMARY_TIMEOUT = 25
MAX_NAME = 80
# Picked before measuring, not tuned on the eval: enough to lift a fact the
# question reaches through the graph past a near tie, not past a clearly
# better match.
GRAPH_BONUS = 0.08
_STOP = {"of", "in", "at", "the", "a", "an", "to", "for", "with", "on", "by", "is", "has", "user", "users"}

GRAPH_RUBRIC = (
    "For each semantic fact, mentions lists the specific people, places, organisations, projects, things or "
    "topics it names, other than the user, as {\"name\": ..., \"kind\": ...} with kind one of person, place, "
    "org, project, thing, topic, using the name the user uses ('Mom', 'Riya', 'Lumora', 'Bangalore'); [] when "
    "there are none. relation is the fact as one triple when it links two of them, or the user and one of "
    "them: {\"subject\": ..., \"predicate\": ..., \"object\": ...}, with \"User\" for the user and the "
    "predicate a short snake_case verb phrase that reads as a sentence from subject to object ('lives_in', "
    "'works_at', 'manager_of', 'sister_of', 'allergic_to'). Mind the direction: 'User's manager is Sam' is "
    "{\"subject\": \"Sam\", \"predicate\": \"manager_of\", \"object\": \"User\"} (Sam is the manager), and "
    "'Neha is the user's sister' is Neha sister_of User. null when the fact is not such a link."
)


# ---- Names ----------------------------------------------------------------

def key_of(name: Optional[str]) -> str:
    return " ".join(re.sub(r"[^\w\s'.-]", " ", (name or "").lower()).split())[:MAX_NAME]


def is_self(name: Optional[str]) -> bool:
    from agent.people import SELF_NAMES
    return key_of(name) in SELF_NAMES or key_of(name) in {"user's", "the user's"}


def _is_user(name: Optional[str]) -> bool:
    """For a relation's end: the user only when named as such, not when empty."""
    return bool(key_of(name)) and is_self(name)


def clean_kind(kind: Optional[str], default: str = "thing") -> str:
    k = (kind or "").strip().lower()
    aliases = {"organisation": "org", "organization": "org", "company": "org", "city": "place",
               "country": "place", "user": "person", "other": default}
    k = aliases.get(k, k)
    return k if k in KINDS else default


def _predicate(p: Optional[str]) -> Optional[str]:
    p = re.sub(r"[^a-z0-9_ ]", "", (p or "").strip().lower()).replace(" ", "_")
    p = re.sub(r"_+", "_", p).strip("_")
    return p[:60] or None


class Index:
    """The user's entities by key and alias, loaded once per operation."""
    def __init__(self, db, user_id: str):
        self.db, self.user_id = db, user_id
        self.by_key: Dict[str, Entity] = {}
        for e in db.query(Entity).filter(Entity.user_id == user_id).all():
            self._add(e)

    def _add(self, e: Entity) -> None:
        self.by_key.setdefault(e.key, e)
        for a in e.aliases or []:
            self.by_key.setdefault(a, e)

    def entities(self) -> List[Entity]:
        return list({e.id: e for e in self.by_key.values()}.values())

    def resolve(self, name: Optional[str], kind: Optional[str], now: datetime) -> Optional[Entity]:
        """The entity this name means, made if new. None for the user or an empty name."""
        key = key_of(name)
        if not key or is_self(name):
            return None
        kind = clean_kind(kind)
        e = self.by_key.get(key)
        if e is None and kind == "person":
            first = key.split()[0]
            people = [x for x in self.entities() if x.kind == "person"]
            if " " in key:
                # "Riya" with no known surname, or one already known to be
                # this surname. A "Riya" known as Riya Sharma is not Riya Kapoor.
                cands = [x for x in people if x.key == first and not any(
                    " " in a and a.split()[0] == first and a != key for a in (x.aliases or []))]
            else:
                cands = [x for x in people if x.key.split()[0] == key]
            if len(cands) == 1:
                e = cands[0]
                if key != e.key and key not in (e.aliases or []):
                    e.aliases = list(e.aliases or []) + [key]
                    # The fuller name is the better one to show.
                    if len(key) > len(e.key):
                        e.name = " ".join((name or "").split())[:MAX_NAME]
                    e.updated_at = now
                self.by_key[key] = e
        if e is not None:
            if e.kind == "thing" and kind != "thing":
                e.kind = kind  # a more specific kind than the default
            return e
        e = Entity(id=new_id(), user_id=self.user_id, kind=kind, name=" ".join((name or "").split())[:MAX_NAME],
                   key=key, aliases=[], created_at=now, updated_at=now)
        self.db.add(e)
        self._add(e)
        return e


# ---- Linking facts -------------------------------------------------------

def _link(db, user_id: str, fact_id: str, entity: Entity) -> None:
    exists = db.query(FactEntity.id).filter(FactEntity.fact_id == fact_id, FactEntity.entity_id == entity.id).first()
    if not exists:
        db.add(FactEntity(id=new_id(), user_id=user_id, fact_id=fact_id, entity_id=entity.id))


def link_fact(db, index: Index, fact: SemanticFact, mentions: Optional[Iterable[Dict[str, Any]]],
              relation: Optional[Dict[str, Any]], now: datetime, mark: bool = True) -> Dict[str, Any]:
    """Attach a fact to the entities it mentions and record its relation.
    The fact's own `entity` (what the extractor filed it under) always counts
    as a mention. The caller commits."""
    db.flush()
    linked: Dict[str, Entity] = {}
    pairs: List[Tuple[Optional[str], Optional[str]]] = []
    if fact.entity and not is_self(fact.entity):
        pairs.append((fact.entity, "person" if fact.entity_type == "person" else None))
    for m in mentions or []:
        if isinstance(m, dict):
            pairs.append((m.get("name"), m.get("kind")))
    for name, kind in pairs:
        e = index.resolve(name, kind, now)
        if e is not None:
            linked[e.id] = e
    db.flush()
    for e in linked.values():
        _link(db, index.user_id, fact.id, e)

    rel = None
    if isinstance(relation, dict) and relation.get("predicate"):
        pred = _predicate(relation.get("predicate"))
        subj_name, obj_name = relation.get("subject"), relation.get("object")
        subj = None if is_self(subj_name) else index.resolve(subj_name, None, now)
        obj = None if is_self(obj_name) else index.resolve(obj_name, None, now)
        db.flush()
        # An empty end is the user only when the model said so; a name that
        # didn't resolve means no relation, not one about the user.
        ends_ok = (subj is not None or _is_user(subj_name)) and (obj is not None or _is_user(obj_name))
        if pred and ends_ok and (subj or obj):
            db.query(Relation).filter(Relation.fact_id == fact.id).delete(synchronize_session=False)
            rel = Relation(id=new_id(), user_id=index.user_id, subject_id=subj.id if subj else None, predicate=pred,
                           object_id=obj.id if obj else None, fact_id=fact.id, created_at=now)
            db.add(rel)
            for e in (subj, obj):
                if e is not None:
                    _link(db, index.user_id, fact.id, e)
                    linked[e.id] = e
    if mark:
        fact.graph_at = now
    return {"entities": [e.name for e in linked.values()], "relation": rel.predicate if rel else None}


def ingest(user_id: str, fact_id: str, mentions, relation) -> Optional[Dict[str, Any]]:
    """Link one newly stored fact (from the extractor). Best effort."""
    now = datetime.utcnow()
    try:
        with database.SessionLocal() as db:
            fact = db.query(SemanticFact).filter(SemanticFact.id == fact_id, SemanticFact.user_id == user_id).first()
            if not fact:
                return None
            out = link_fact(db, Index(db, user_id), fact, mentions, relation, now)
            db.commit()
            return out
    except Exception as e:
        print(f"  Entity pass failed for {fact_id}: {type(e).__name__}: {str(e)[:120]}")
        return None


def ensure(user_id: str) -> int:
    """Link every fact with no entity yet to the one it was filed under. Free
    (no model) and idempotent; the facts stay unread for `scan`."""
    now = datetime.utcnow()
    with database.SessionLocal() as db:
        linked_ids = db.query(FactEntity.fact_id).filter(FactEntity.user_id == user_id).subquery().select()
        facts = (
            db.query(SemanticFact)
            .filter(SemanticFact.user_id == user_id, SemanticFact.graph_at.is_(None), ~SemanticFact.id.in_(linked_ids))
            .all()
        )
        facts = [f for f in facts if f.entity and not is_self(f.entity)]
        if not facts:
            return 0
        index = Index(db, user_id)
        for f in facts:
            link_fact(db, index, f, [], None, now, mark=False)
        db.commit()
        return len(facts)


SCAN_SYSTEM = (
    "You read a person's memories and say who and what each one is about. For each numbered fact (written "
    "about 'the user'), give mentions and relation as defined here. " + GRAPH_RUBRIC + " "
    'Output ONLY a JSON object, no markdown: {"items": {"<number>": {"mentions": [...], "relation": {...} or null}}}'
)


async def read_batch(texts: List[str], llm=None) -> List[Dict[str, Any]]:
    """Mentions and relation for each fact text, from the background model."""
    from langchain_core.messages import HumanMessage, SystemMessage
    if llm is None:
        from agent.models import background_llm
        llm = background_llm(temperature=0.0)
    numbered = "\n".join(f"{i}. {t}" for i, t in enumerate(texts, 1))
    resp = await llm.ainvoke([SystemMessage(content=SCAN_SYSTEM), HumanMessage(content=numbered)])
    raw = str(resp.content or "").strip()
    raw = re.sub(r"^```(?:json)?|```$", "", raw).strip()
    items = (json.loads(raw) or {}).get("items") or {}
    out = []
    for i in range(1, len(texts) + 1):
        item = items.get(str(i)) or {}
        out.append({"mentions": item.get("mentions") or [], "relation": item.get("relation")})
    return out


async def scan(user_id: str, limit: int = 60, llm=None) -> Dict[str, int]:
    """Read up to `limit` current facts the entity pass hasn't seen. Stops
    and resumes cleanly: a fact is marked only once its batch is stored."""
    ensure(user_id)
    done = 0
    while done < limit:
        with database.SessionLocal() as db:
            batch = (
                db.query(SemanticFact)
                .filter(SemanticFact.user_id == user_id, SemanticFact.graph_at.is_(None), active_facts_clause())
                .order_by(SemanticFact.created_at.asc())
                .limit(min(SCAN_BATCH, limit - done))
                .all()
            )
            pending = [(f.id, f.fact) for f in batch]
        if not pending:
            break
        results = await read_batch([t for _, t in pending], llm)
        now = datetime.utcnow()
        with database.SessionLocal() as db:
            index = Index(db, user_id)
            for (fid, _), r in zip(pending, results):
                fact = db.query(SemanticFact).filter(SemanticFact.id == fid, SemanticFact.user_id == user_id).first()
                if fact:
                    link_fact(db, index, fact, r["mentions"], r["relation"], now)
            db.commit()
        done += len(pending)
    with database.SessionLocal() as db:
        remaining = db.query(SemanticFact).filter(
            SemanticFact.user_id == user_id, SemanticFact.graph_at.is_(None), active_facts_clause()
        ).count()
    return {"scanned": done, "remaining": remaining}


# ---- Reading -------------------------------------------------------------

def _utc(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def _active_fact_ids(db, user_id: str, ids: Iterable[str]) -> set:
    ids = list(set(ids))
    if not ids:
        return set()
    return {r[0] for r in db.query(SemanticFact.id).filter(
        SemanticFact.user_id == user_id, SemanticFact.id.in_(ids), active_facts_clause()).all()}


def list_entities(user_id: str, q: Optional[str] = None, kind: Optional[str] = None) -> List[Dict[str, Any]]:
    ensure(user_id)
    with database.SessionLocal() as db:
        ents = db.query(Entity).filter(Entity.user_id == user_id).all()
        links = db.query(FactEntity.entity_id, FactEntity.fact_id).filter(FactEntity.user_id == user_id).all()
        active = _active_fact_ids(db, user_id, [f for _, f in links])
        counts: Dict[str, int] = {}
        for eid, fid in links:
            if fid in active:
                counts[eid] = counts.get(eid, 0) + 1
        needle = key_of(q) if q else ""
        out = []
        for e in ents:
            if kind and e.kind != kind:
                continue
            if needle and needle not in e.key and not any(needle in a for a in e.aliases or []):
                continue
            out.append({"id": e.id, "name": e.name, "kind": e.kind, "aliases": e.aliases or [],
                        "fact_count": counts.get(e.id, 0), "updated_at": _utc(e.updated_at)})
    out.sort(key=lambda x: (-x["fact_count"], x["name"].lower()))
    return out


def _names(e: Entity) -> List[str]:
    return [e.name] + [a for a in (e.aliases or []) if a != e.key]


def _mentions_any(text: str, names: List[str]) -> bool:
    from agent.people import _mention_pattern
    return any(_mention_pattern(n).search(text or "") for n in names if n and len(n) >= 2)


def verb_for_you(phrase: str) -> str:
    """'works at' -> 'work at', 'is allergic to' -> 'are allergic to', for "You ..."."""
    words = phrase.split(" ")
    first = {"is": "are", "has": "have", "does": "do", "was": "were"}.get(words[0])
    if first is None:
        w = words[0]
        first = w[:-1] if len(w) > 3 and w.endswith("s") and not w.endswith("ss") else w
    return " ".join([first] + words[1:])


def describe_relation(r: Relation, names: Dict[Optional[str], str]) -> str:
    phrase = r.predicate.replace("_", " ")
    if r.subject_id:
        subject = names.get(r.subject_id, "?")
    else:
        subject, phrase = "You", verb_for_you(phrase)
    obj = names.get(r.object_id, "?") if r.object_id else "you"
    return f"{subject} {phrase} {obj}"


def detail(user_id: str, entity_id: str, now: Optional[datetime] = None) -> Optional[Dict[str, Any]]:
    """Everything on an entity's page, without the model's summary."""
    from database import CalendarEvent, Decision, OpenLoop
    now = now or datetime.utcnow()
    ensure(user_id)
    with database.SessionLocal() as db:
        e = db.query(Entity).filter(Entity.id == entity_id, Entity.user_id == user_id).first()
        if not e:
            return None
        fact_ids = [r[0] for r in db.query(FactEntity.fact_id).filter(FactEntity.entity_id == e.id).all()]
        facts = db.query(SemanticFact).filter(SemanticFact.user_id == user_id, SemanticFact.id.in_(fact_ids)).all() if fact_ids else []
        active = {f.id for f in db.query(SemanticFact.id).filter(
            SemanticFact.user_id == user_id, SemanticFact.id.in_(fact_ids), active_facts_clause()).all()} if fact_ids else set()
        rels = db.query(Relation).filter(
            Relation.user_id == user_id, (Relation.subject_id == e.id) | (Relation.object_id == e.id)
        ).all()
        other_ids = {x for r in rels for x in (r.subject_id, r.object_id) if x and x != e.id}
        names = {x.id: x.name for x in db.query(Entity).filter(Entity.id.in_(list(other_ids) + [e.id])).all()}
        names[None] = "You"
        rel_facts = {f.id: f for f in db.query(SemanticFact).filter(
            SemanticFact.id.in_([r.fact_id for r in rels])).all()} if rels else {}
        rel_active = _active_fact_ids(db, user_id, rel_facts.keys())

        all_names = _names(e)
        loops = [
            {"id": l.id, "description": l.description, "status": l.status}
            for l in db.query(OpenLoop).filter(OpenLoop.user_id == user_id, OpenLoop.status == "open").all()
            if _mentions_any(l.description, all_names)
        ]
        decisions = [
            {"id": d.id, "title": d.title, "status": d.status}
            for d in db.query(Decision).filter(Decision.user_id == user_id).all()
            if _mentions_any(f"{d.title} {d.context or ''}", all_names)
        ][:10]
        events = []
        for ev in db.query(CalendarEvent).filter(CalendarEvent.user_id == user_id).order_by(CalendarEvent.starts_at).all():
            attendees = " ".join(a.get("name", "") for a in (ev.attendees or []))
            if _mentions_any(f"{ev.title} {attendees}", all_names):
                events.append({"title": ev.title, "starts_at": _utc(ev.starts_at), "key": ev.occurrence_key,
                               "upcoming": bool(ev.starts_at and ev.starts_at >= now)})
        people_bits = None
        if e.kind == "person":
            from agent.people import _last_message_mention, _summarize
            person_facts = [f for f in facts if f.id in active]
            mentions = _last_message_mention(db, user_id, e.name)[:5]
            people_bits = {
                "mentions": [{"session_id": m.session_id, "timestamp": _utc(m.timestamp), "text": m.content[:240]}
                             for m in mentions],
            }
            if person_facts:
                s = _summarize(key_of(e.name), person_facts, db, user_id, now)
                people_bits.update({"relation": s["relation"], "birthday": s["birthday"],
                                    "last_mentioned": s["last_mentioned"], "drifting": s["drifting"]})

        return {
            "id": e.id, "name": e.name, "kind": e.kind, "key": e.key, "aliases": e.aliases or [],
            "summary": e.summary,
            "facts": [
                {"id": f.id, "fact": f.fact, "category": f.category, "status": "active" if f.id in active else (f.status or "active"),
                 "learned": _utc(f.created_at or f.timestamp), "valid_until": _utc(f.valid_until)}
                for f in sorted(facts, key=lambda f: f.created_at or f.timestamp or now, reverse=True)
            ],
            "relations": [
                {"id": r.id, "text": describe_relation(r, names), "predicate": r.predicate,
                 "subject": {"id": r.subject_id, "name": names.get(r.subject_id, "You")},
                 "object": {"id": r.object_id, "name": names.get(r.object_id, "You")},
                 "fact_id": r.fact_id, "current": r.fact_id in rel_active}
                for r in rels
            ],
            "commitments": loops,
            "decisions": decisions,
            "events": events[-10:],
            "person": people_bits,
        }


def neighbors(user_id: str, entity_id: str) -> Optional[Dict[str, Any]]:
    """The entity, what it is related to, and what it is mentioned with, for
    the graph view. Only current facts count."""
    with database.SessionLocal() as db:
        e = db.query(Entity).filter(Entity.id == entity_id, Entity.user_id == user_id).first()
        if not e:
            return None
        nodes: Dict[str, Dict[str, Any]] = {e.id: {"id": e.id, "name": e.name, "kind": e.kind}}
        edges: List[Dict[str, Any]] = []
        rels = db.query(Relation).filter(
            Relation.user_id == user_id, (Relation.subject_id == e.id) | (Relation.object_id == e.id)
        ).all()
        current = _active_fact_ids(db, user_id, [r.fact_id for r in rels])
        my_facts = [r[0] for r in db.query(FactEntity.fact_id).filter(FactEntity.entity_id == e.id).all()]
        my_active = _active_fact_ids(db, user_id, my_facts)
        co = db.query(FactEntity.entity_id, FactEntity.fact_id).filter(
            FactEntity.fact_id.in_(list(my_active)), FactEntity.entity_id != e.id).all() if my_active else []
        others = {x for r in rels for x in (r.subject_id, r.object_id) if x} | {c[0] for c in co}
        for x in db.query(Entity).filter(Entity.id.in_(list(others))).all():
            nodes[x.id] = {"id": x.id, "name": x.name, "kind": x.kind}
        related = set()
        for r in rels:
            if r.fact_id not in current:
                continue
            s, o = r.subject_id or "self", r.object_id or "self"
            if "self" in (s, o):
                nodes["self"] = {"id": "self", "name": "You", "kind": "person"}
            edges.append({"source": s, "target": o, "label": r.predicate.replace("_", " "), "kind": "relation"})
            related.add(o if s == e.id else s)
        together: Dict[str, int] = {}
        for eid, _ in co:
            if eid not in related:
                together[eid] = together.get(eid, 0) + 1
        for eid, n in together.items():
            edges.append({"source": e.id, "target": eid, "label": f"mentioned together ({n})", "kind": "co", "weight": n})
        used = {e.id} | {x for ed in edges for x in (ed["source"], ed["target"])}
        return {"center": e.id, "nodes": [n for k, n in nodes.items() if k in used], "edges": edges}


def find(user_id: str, name: str) -> Optional[str]:
    """The id of the entity a name means, if any."""
    ensure(user_id)
    with database.SessionLocal() as db:
        e = Index(db, user_id).by_key.get(key_of(name))
        return e.id if e else None


# ---- Editing -------------------------------------------------------------

class EditError(Exception):
    pass


def _get(db, user_id: str, entity_id: str) -> Entity:
    e = db.query(Entity).filter(Entity.id == entity_id, Entity.user_id == user_id).first()
    if not e:
        raise EditError("not found")
    return e


def merge(user_id: str, keep_id: str, drop_id: str) -> Dict[str, Any]:
    """Make two entities one. The kept one gains the other's facts, relations and names."""
    if keep_id == drop_id:
        raise EditError("Pick two different entities.")
    with database.SessionLocal() as db:
        keep, drop = _get(db, user_id, keep_id), _get(db, user_id, drop_id)
        have = {r[0] for r in db.query(FactEntity.fact_id).filter(FactEntity.entity_id == keep.id).all()}
        for fe in db.query(FactEntity).filter(FactEntity.entity_id == drop.id).all():
            if fe.fact_id in have:
                db.delete(fe)
            else:
                fe.entity_id = keep.id
        db.query(Relation).filter(Relation.subject_id == drop.id).update({Relation.subject_id: keep.id}, synchronize_session=False)
        db.query(Relation).filter(Relation.object_id == drop.id).update({Relation.object_id: keep.id}, synchronize_session=False)
        keep.aliases = sorted(set(keep.aliases or []) | {drop.key} | set(drop.aliases or []) - {keep.key})
        if keep.kind == "thing" and drop.kind != "thing":
            keep.kind = drop.kind
        keep.summary = keep.summary_hash = None
        keep.updated_at = datetime.utcnow()
        db.delete(drop)
        db.commit()
        return {"id": keep.id, "name": keep.name, "aliases": keep.aliases}


def update(user_id: str, entity_id: str, name: Optional[str] = None, kind: Optional[str] = None,
           remove_alias: Optional[str] = None) -> Dict[str, Any]:
    with database.SessionLocal() as db:
        e = _get(db, user_id, entity_id)
        if name is not None:
            new_key = key_of(name)
            if not new_key or is_self(name):
                raise EditError("That name can't be used.")
            clash = Index(db, user_id).by_key.get(new_key)
            if clash and clash.id != e.id:
                raise EditError(f"{clash.name} already has that name. Merge the two instead.")
            if new_key != e.key:
                e.aliases = sorted((set(e.aliases or []) | {e.key}) - {new_key})
                e.key = new_key
            e.name = " ".join(name.split())[:MAX_NAME]
        if kind is not None:
            if kind not in KINDS:
                raise EditError("Unknown kind.")
            e.kind = kind
        if remove_alias is not None:
            e.aliases = [a for a in (e.aliases or []) if a != key_of(remove_alias)]
        e.updated_at = datetime.utcnow()
        db.commit()
        return {"id": e.id, "name": e.name, "kind": e.kind, "aliases": e.aliases or []}


def unlink_fact(user_id: str, entity_id: str, fact_id: str) -> bool:
    """This fact isn't about this entity: drop the link and the relation it gave."""
    with database.SessionLocal() as db:
        e = _get(db, user_id, entity_id)
        n = db.query(FactEntity).filter(FactEntity.entity_id == e.id, FactEntity.fact_id == fact_id).delete(synchronize_session=False)
        db.query(Relation).filter(
            Relation.fact_id == fact_id, (Relation.subject_id == e.id) | (Relation.object_id == e.id)
        ).delete(synchronize_session=False)
        e.summary = e.summary_hash = None
        db.commit()
        return n > 0


def delete(user_id: str, entity_id: str) -> bool:
    """Remove an entity from the graph. Its facts stay."""
    with database.SessionLocal() as db:
        e = _get(db, user_id, entity_id)
        db.query(FactEntity).filter(FactEntity.entity_id == e.id).delete(synchronize_session=False)
        db.query(Relation).filter((Relation.subject_id == e.id) | (Relation.object_id == e.id)).delete(synchronize_session=False)
        db.delete(e)
        db.commit()
        return True


def forget_links(db, user_id: str, fact_ids: List[str]) -> None:
    """For agent/expiry.py forget_facts: drop the links and relations of
    facts being deleted, clear summaries that may quote them, and delete
    entities nothing mentions any more. The caller commits."""
    if not fact_ids:
        return
    touched = {r[0] for r in db.query(FactEntity.entity_id).filter(
        FactEntity.user_id == user_id, FactEntity.fact_id.in_(fact_ids)).all()}
    for r in db.query(Relation).filter(Relation.user_id == user_id, Relation.fact_id.in_(fact_ids)).all():
        touched |= {x for x in (r.subject_id, r.object_id) if x}
    db.query(FactEntity).filter(FactEntity.user_id == user_id, FactEntity.fact_id.in_(fact_ids)).delete(synchronize_session=False)
    db.query(Relation).filter(Relation.user_id == user_id, Relation.fact_id.in_(fact_ids)).delete(synchronize_session=False)
    db.flush()
    for e in db.query(Entity).filter(Entity.user_id == user_id, Entity.id.in_(list(touched))).all() if touched else []:
        still = db.query(FactEntity.id).filter(FactEntity.entity_id == e.id).first() or db.query(Relation.id).filter(
            (Relation.subject_id == e.id) | (Relation.object_id == e.id)).first()
        if still:
            e.summary = e.summary_hash = None
        else:
            db.delete(e)


# ---- Summary -------------------------------------------------------------

SUMMARY_PROMPT = (
    "Write two or three plain sentences about who or what this is to the user, from the notes below. Use only "
    "what the notes say and never add anything. Address the user as 'you'. No list, no heading."
)


async def summary(user_id: str, entity_id: str, llm=None) -> Optional[str]:
    """The entity's summary, rewritten when its current facts change. None if
    there's nothing to say or no model."""
    d = detail(user_id, entity_id)
    if not d:
        return None
    current = [f["fact"] for f in d["facts"] if f["status"] == "active"]
    rels = [r["text"] for r in d["relations"] if r["current"]]
    if not current:
        return None
    notes = f"About: {d['name']} ({d['kind']})\n" + "\n".join(f"- {t}" for t in current[:30] + rels[:10])
    digest = hashlib.sha256(notes.encode()).hexdigest()[:32]
    with database.SessionLocal() as db:
        e = _get(db, user_id, entity_id)
        if e.summary_hash == digest and e.summary:
            return e.summary
    from langchain_core.messages import HumanMessage, SystemMessage
    if llm is None:
        from agent.models import background_llm
        llm = background_llm(temperature=0.2)
    try:
        resp = await asyncio.wait_for(llm.ainvoke([SystemMessage(content=SUMMARY_PROMPT), HumanMessage(content=notes)]),
                                      SUMMARY_TIMEOUT)
    except Exception as ex:
        print(f"  Entity summary failed: {type(ex).__name__}")
        return None
    text = " ".join(str(resp.content or "").split())[:800] or None
    if text:
        with database.SessionLocal() as db:
            e = _get(db, user_id, entity_id)
            e.summary, e.summary_hash = text, digest
            db.commit()
    return text


# ---- Retrieval -----------------------------------------------------------

def query_entities(db, user_id: str, query: str) -> List[Tuple[Entity, str]]:
    """Entities a question reaches: by name or alias, and through a relation
    of the user's that it names ("my manager"). Each with how it was reached."""
    from agent.people import _mention_pattern
    q = query or ""
    index = Index(db, user_id)
    out: Dict[str, Tuple[Entity, str]] = {}
    for key, e in index.by_key.items():
        if len(key) >= 3 and _mention_pattern(key).search(q):
            out.setdefault(e.id, (e, "named"))
    # A role the user names as theirs: "my manager", "my skip-level manager",
    # "meri behen". A relation of the user's matches when every word of its
    # predicate (bar "of", "in" and the like) is in that phrase, so "my
    # manager" doesn't reach a skip-level manager, and a stray word ("work",
    # "skip") reaches nothing.
    roles = [set(re.findall(r"[a-z]+", m.group(1)))
             for m in re.finditer(r"\b(?:my|mera|meri|mere)\s+((?:[a-z]+[\s-]){0,2}[a-z]+)", q.lower())]
    if roles:
        rels = db.query(Relation).filter(
            Relation.user_id == user_id, (Relation.subject_id.is_(None)) | (Relation.object_id.is_(None))
        ).all()
        current = _active_fact_ids(db, user_id, [r.fact_id for r in rels])
        ids = set()
        for r in rels:
            words = {w for w in r.predicate.split("_") if w not in _STOP}
            if r.fact_id in current and words and any(words <= role for role in roles):
                ids.add(r.subject_id or r.object_id)
        for e in db.query(Entity).filter(Entity.id.in_(list(ids))).all() if ids else []:
            out.setdefault(e.id, (e, "relation"))
    return list(out.values())


def graph_fact_ids(db, user_id: str, query: str, limit: int = 12) -> List[str]:
    """Facts a question reaches through the graph: those about the entities
    it names or reaches by relation, and the facts behind those entities'
    relations. Superseded and expired facts are left out."""
    reached = query_entities(db, user_id, query)
    if not reached:
        return []
    ids = [e.id for e, _ in reached]
    fact_ids = [r[0] for r in db.query(FactEntity.fact_id).filter(FactEntity.entity_id.in_(ids)).all()]
    fact_ids += [r.fact_id for r in db.query(Relation).filter(
        (Relation.subject_id.in_(ids)) | (Relation.object_id.in_(ids))).all()]
    active = _active_fact_ids(db, user_id, fact_ids)
    ordered = list(dict.fromkeys(f for f in fact_ids if f in active))
    return ordered[:limit]
