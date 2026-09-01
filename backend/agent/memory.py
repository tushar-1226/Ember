import os
import json
import uuid
import requests
from typing import List, Dict, Any, Optional
from datetime import datetime

from sqlalchemy import func
from database import SessionLocal, SemanticFact, ProceduralWorkflow, MemoryEmbedding, DocumentChunk, redis_client

# Embedding configuration
EMBED_API_KEY = os.getenv("NEMOTRON_API_KEY", "")
EMBED_BASE_URL = "https://integrate.api.nvidia.com/v1"
EMBED_MODEL = "nvidia/nemotron-3-embed-1b"  # 2048-dim — nv-embedqa-e5-v5 (1024-dim) reached NIM end-of-life 2026-08-25


def get_embedding(text: str) -> Optional[List[float]]:
    """Get embedding vector from NVIDIA NIM embedding API."""
    if not text or not text.strip():
        return None
        
    try:
        headers = {
            "Authorization": f"Bearer {EMBED_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": EMBED_MODEL,
            "input": [text[:1500]],  # Truncate to avoid token limits
            "input_type": "passage",
            "encoding_format": "float",
        }
        resp = requests.post(
            f"{EMBED_BASE_URL}/embeddings",
            headers=headers,
            json=payload,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if "data" in data and len(data["data"]) > 0:
            return data["data"][0]["embedding"]
    except requests.exceptions.RequestException as e:
        error_details = e.response.text if e.response is not None else str(e)
        print(f"  Embedding API error: {e}. Details: {error_details}")
    except Exception as e:
        print(f"  Embedding API error: {e}")
    return None


def get_query_embedding(text: str) -> Optional[List[float]]:
    """Get embedding vector optimized for query (retrieval) use case."""
    if not text or not text.strip():
        return None
        
    try:
        headers = {
            "Authorization": f"Bearer {EMBED_API_KEY}",
            "Content-Type": "application/json",
        }
        payload = {
            "model": EMBED_MODEL,
            "input": [text[:1500]],
            "input_type": "query",
            "encoding_format": "float",
        }
        resp = requests.post(
            f"{EMBED_BASE_URL}/embeddings",
            headers=headers,
            json=payload,
            timeout=15,
        )
        resp.raise_for_status()
        data = resp.json()
        if "data" in data and len(data["data"]) > 0:
            return data["data"][0]["embedding"]
    except Exception as e:
        print(f"  Query embedding API error: {e}")
    return None


class MemoryStore:
    # ------------------------------------------------------------------------
    # SENSORY BUFFER (Redis)
    # ------------------------------------------------------------------------
    @staticmethod
    def add_to_sensory_buffer(session_id: str, data: dict, ttl_seconds: int = 3600):
        """Stores short-term sensory data in Redis with a TTL."""
        key = f"sensory:{session_id}"
        # Append to a Redis list
        redis_client.rpush(key, json.dumps(data))
        redis_client.expire(key, ttl_seconds)

    @staticmethod
    def get_sensory_buffer(session_id: str) -> List[dict]:
        """Retrieves short-term sensory data from Redis."""
        key = f"sensory:{session_id}"
        items = redis_client.lrange(key, 0, -1)
        return [json.loads(item) for item in items]

    # ------------------------------------------------------------------------
    # EMBEDDING HELPERS
    # ------------------------------------------------------------------------
    @staticmethod
    def embed_and_store(memory_id: str, memory_type: str, content: str, user_id: Optional[str] = None) -> None:
        """Embed a memory and store its vector in the database."""
        embedding = get_embedding(content)
        if embedding is None:
            print(f"  Skipping embedding for {memory_type}:{memory_id} — API unavailable")
            return

        with SessionLocal() as db:
            emb = MemoryEmbedding(
                id=str(uuid.uuid4()),
                user_id=user_id,
                memory_type=memory_type,
                memory_id=memory_id,
                content=content,
                embedding=embedding,
                created_at=datetime.utcnow(),
            )
            db.add(emb)
            db.commit()
            print(f" Embedded {memory_type} memory: {content[:60]}...")

    # ------------------------------------------------------------------------
    # SEMANTIC MEMORY (Postgres)
    # ------------------------------------------------------------------------
    @staticmethod
    def get_semantic(user_id: str) -> List[Dict[str, Any]]:
        with SessionLocal() as db:
            facts = db.query(SemanticFact).filter(SemanticFact.user_id == user_id).all()
            return [
                {
                    "id": f.id,
                    "timestamp": f.timestamp.isoformat() if f.timestamp else None,
                    "confidence": f.confidence,
                    "fact": f.fact,
                    "category": f.category,
                    "entity": f.entity,
                    "pinned": bool(f.pinned)
                }
                for f in facts
            ]

    @staticmethod
    def add_semantic(fact: str, category: str, entity: str, user_id: str, confidence: float = 1.0, session_id: Optional[str] = None) -> None:
        with SessionLocal() as db:
            # Dedup: the extractor runs on every message, so the same fact
            # ("The user's name is Tushar") is re-derived constantly. If we
            # already know it, just refresh its recency and skip re-embedding.
            # Scoped to this user so two people stating the same fact don't collide.
            existing = db.query(SemanticFact).filter(
                func.lower(SemanticFact.fact) == fact.strip().lower(),
                SemanticFact.entity == entity,
                SemanticFact.user_id == user_id,
            ).first()
            if existing:
                existing.timestamp = datetime.utcnow()
                existing.confidence = max(existing.confidence or 0.0, confidence)
                if session_id:
                    existing.session_id = session_id
                db.commit()
                return

            fact_id = str(uuid.uuid4())
            new_fact = SemanticFact(
                id=fact_id,
                user_id=user_id,
                fact=fact,
                category=category,
                entity=entity,
                confidence=confidence,
                timestamp=datetime.utcnow(),
                session_id=session_id,
            )
            db.add(new_fact)
            db.commit()

        # Embed asynchronously (fire-and-forget in background)
        MemoryStore.embed_and_store(fact_id, "semantic", f"{entity}: {fact} (category: {category})", user_id=user_id)

    # ------------------------------------------------------------------------
    # PROCEDURAL MEMORY (Postgres)
    # ------------------------------------------------------------------------
    @staticmethod
    def get_procedural(user_id: str) -> List[Dict[str, Any]]:
        with SessionLocal() as db:
            workflows = db.query(ProceduralWorkflow).filter(ProceduralWorkflow.user_id == user_id).all()
            return [
                {
                    "id": w.id,
                    "timestamp": w.timestamp.isoformat() if w.timestamp else None,
                    "confidence": w.confidence,
                    "name": w.name,
                    "description": w.description,
                    "steps": w.steps,
                    "enabled": w.enabled
                }
                for w in workflows
            ]

    @staticmethod
    def add_procedural(name: str, description: str, steps: List[str], user_id: str, confidence: float = 1.0, session_id: Optional[str] = None) -> None:
        workflow_id = str(uuid.uuid4())
        with SessionLocal() as db:
            new_workflow = ProceduralWorkflow(
                id=workflow_id,
                user_id=user_id,
                name=name,
                description=description,
                steps=steps,
                confidence=confidence,
                timestamp=datetime.utcnow(),
                enabled=True,
                session_id=session_id,
            )
            db.add(new_workflow)
            db.commit()

        # Embed the workflow
        steps_text = " → ".join(steps) if steps else ""
        MemoryStore.embed_and_store(workflow_id, "procedural", f"{name}: {description}. Steps: {steps_text}", user_id=user_id)

    # ------------------------------------------------------------------------
    # MEMORY SEARCH (Vector Similarity via pgvector)
    # ------------------------------------------------------------------------
    @staticmethod
    def search_memories(query: str, user_id: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Search memories by semantic similarity using pgvector cosine distance, scoped to this user."""
        query_emb = get_query_embedding(query)
        if query_emb is None:
            return []

        results = []
        with SessionLocal() as db:
            # Use pgvector cosine distance operator <=>
            distance_col = MemoryEmbedding.embedding.cosine_distance(query_emb).label("distance")
            rows = (
                db.query(MemoryEmbedding, distance_col)
                .filter(MemoryEmbedding.user_id == user_id)
                .order_by(distance_col)
                .limit(top_k)
                .all()
            )

            for row, distance in rows:
                # Fetch the source memory for confidence + provenance info
                confidence = 1.0
                timestamp = None
                if row.memory_type == "semantic":
                    source = db.query(SemanticFact).filter(SemanticFact.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence or 1.0
                        timestamp = source.timestamp
                elif row.memory_type == "procedural":
                    source = db.query(ProceduralWorkflow).filter(ProceduralWorkflow.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence or 1.0
                        timestamp = source.timestamp

                results.append({
                    "id": row.id,
                    "memory_type": row.memory_type,
                    "memory_id": row.memory_id,
                    "content": row.content,
                    "confidence": confidence,
                    "timestamp": timestamp.isoformat() if timestamp else None,
                    "similarity": round(max(0.0, 1.0 - min(float(distance), 1.0)), 4),
                })

        return results

    @staticmethod
    def search_memories_weighted(query: str, user_id: str, top_k: int = 5, pool_size: int = 20) -> List[Dict[str, Any]]:
        """Same candidate pool as `search_memories`, but re-ranked by a
        combined signal (similarity + confidence + recency) instead of raw
        vector distance alone — the consolidation/decay-aware alternative
        the Memory Lab compares against the naive ordering."""
        query_emb = get_query_embedding(query)
        if query_emb is None:
            return []

        now = datetime.utcnow()
        candidates = []
        with SessionLocal() as db:
            distance_col = MemoryEmbedding.embedding.cosine_distance(query_emb).label("distance")
            rows = (
                db.query(MemoryEmbedding, distance_col)
                .filter(MemoryEmbedding.user_id == user_id)
                .order_by(distance_col)
                .limit(pool_size)
                .all()
            )

            for row, distance in rows:
                confidence = 1.0
                last_touched = None
                if row.memory_type == "semantic":
                    source = db.query(SemanticFact).filter(SemanticFact.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence if source.confidence is not None else 1.0
                        last_touched = source.last_accessed or source.timestamp
                elif row.memory_type == "procedural":
                    source = db.query(ProceduralWorkflow).filter(ProceduralWorkflow.id == row.memory_id).first()
                    if source:
                        confidence = source.confidence if source.confidence is not None else 1.0
                        last_touched = source.timestamp

                # Cosine distance is 0 (identical) to ~2 (opposite); clamp to
                # keep the similarity term in [0, 1] for a stable blend.
                similarity = max(0.0, 1.0 - min(float(distance), 1.0))
                days_since = max(0.0, (now - last_touched).total_seconds() / 86400.0) if last_touched else 30.0
                recency = 1.0 / (1.0 + days_since / 14.0)

                weighted_score = 0.6 * similarity + 0.3 * max(0.0, min(1.0, confidence)) + 0.1 * recency

                candidates.append({
                    "id": row.id,
                    "memory_type": row.memory_type,
                    "memory_id": row.memory_id,
                    "content": row.content,
                    "confidence": confidence,
                    "similarity": round(similarity, 4),
                    "score": round(weighted_score, 4),
                })

        candidates.sort(key=lambda c: c["score"], reverse=True)
        return candidates[:top_k]

        return results

    # ------------------------------------------------------------------------
    # DOCUMENT CHUNK SEARCH (Vector Similarity for uploaded files)
    # ------------------------------------------------------------------------
    @staticmethod
    def search_document_chunks(query: str, session_id: str, top_k: int = 5) -> List[Dict[str, Any]]:
        """Search document chunks by semantic similarity, scoped to a session.

        Not scoped by user_id: a session_id is only ever handed to the caller who
        owns that chat session (verified at the route level), so this stays
        session-scoped like the rest of the chat pipeline.
        """
        if not query or not query.strip():
            with SessionLocal() as db:
                rows = db.query(DocumentChunk).filter(
                    DocumentChunk.session_id == session_id
                ).order_by(DocumentChunk.chunk_index).limit(top_k).all()
                return [
                    {"file_id": r.file_id, "chunk_index": r.chunk_index, "text": r.text}
                    for r in rows
                ]

        query_emb = get_query_embedding(query)
        if query_emb is None:
            return []

        with SessionLocal() as db:
            rows = db.query(DocumentChunk).filter(
                DocumentChunk.session_id == session_id
            ).order_by(
                DocumentChunk.embedding.cosine_distance(query_emb)
            ).limit(top_k).all()

            return [
                {"file_id": r.file_id, "chunk_index": r.chunk_index, "text": r.text}
                for r in rows
            ]

    # ------------------------------------------------------------------------
    # MEMORY CORRECTION
    # ------------------------------------------------------------------------
    @staticmethod
    def correct_memory(memory_id: str, correction: str, user_id: str) -> bool:
        """Apply a user correction to an existing memory record they own. Returns
        False (no-op) if the memory doesn't exist or belongs to someone else."""
        with SessionLocal() as db:
            # Try semantic fact first
            fact = db.query(SemanticFact).filter(
                SemanticFact.id == memory_id, SemanticFact.user_id == user_id
            ).first()
            if fact:
                fact.fact = correction
                fact.confidence = 0.9  # User-corrected confidence
                fact.timestamp = datetime.utcnow()
                db.commit()
                # Re-embed the corrected memory
                emb = db.query(MemoryEmbedding).filter(MemoryEmbedding.memory_id == memory_id).first()
                if emb:
                    db.delete(emb)
                    db.commit()
                MemoryStore.embed_and_store(memory_id, "semantic", f"{fact.entity}: {correction} (category: {fact.category})", user_id=user_id)
                print(f" Semantic fact {memory_id} corrected.")
                return True

            # Try procedural workflow
            workflow = db.query(ProceduralWorkflow).filter(
                ProceduralWorkflow.id == memory_id, ProceduralWorkflow.user_id == user_id
            ).first()
            if workflow:
                workflow.description = correction
                workflow.confidence = 0.9
                workflow.timestamp = datetime.utcnow()
                db.commit()
                emb = db.query(MemoryEmbedding).filter(MemoryEmbedding.memory_id == memory_id).first()
                if emb:
                    db.delete(emb)
                    db.commit()
                steps_text = " → ".join(workflow.steps) if workflow.steps else ""
                MemoryStore.embed_and_store(memory_id, "procedural", f"{workflow.name}: {correction}. Steps: {steps_text}", user_id=user_id)
                print(f" Procedural workflow {memory_id} corrected.")
                return True

            print(f" Memory {memory_id} not found (or not owned by this user) for correction.")
            return False
