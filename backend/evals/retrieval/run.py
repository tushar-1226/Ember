"""Retrieval eval for Ember's memory search.

Seeds the fixed corpus in corpus.yaml into its own database, runs every query
in queries.yaml through each retriever, and reports how often the right
memories come back.

    python -m evals.retrieval.run               # every retriever
    python -m evals.retrieval.run -r vector     # just one
    python -m evals.retrieval.run --misses      # also list what each got wrong
    python -m evals.retrieval.run --check       # validate the YAML, touch nothing

Run it from backend/, or as `emberctl eval` inside `nix develop`.

The eval never touches Ember's own database: it writes to `memoryagent_eval` on
the same server. Embeddings are cached in .dev/evals/ so a rerun makes no API
calls, and the latencies it reports are retrieval only (database and ranking),
not the embedding round trip, which is the same for every retriever.
"""

import argparse
import hashlib
import json
import os
import statistics
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

import yaml

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
REPO = BACKEND.parent
OUT_DIR = REPO / ".dev" / "evals"

EVAL_DB = "memoryagent_eval"
EVAL_USER = "eval-retrieval-user"
ID_PREFIX = "eval:"

K = 5        # recall is measured in the top K, what the agent actually sees
DEPTH = 10   # results fetched per query, for MRR

KINDS = ["paraphrase", "keyword", "procedural", "multi", "superseded", "hinglish"]

sys.path.insert(0, str(BACKEND))


# --------------------------------------------------------------------------
# Dataset
# --------------------------------------------------------------------------

def load_dataset(queries_file: str = "queries.yaml"):
    corpus = yaml.safe_load((HERE / "corpus.yaml").read_text())["memories"]
    queries = yaml.safe_load((HERE / queries_file).read_text())["queries"]
    return corpus, queries


def dataset_hash(queries_file: str = "queries.yaml") -> str:
    h = hashlib.sha256()
    for name in ("corpus.yaml", queries_file, "durability_labels.yaml", "validity_labels.yaml"):
        if (HERE / name).exists():
            h.update((HERE / name).read_bytes())
    return h.hexdigest()[:12]


def validate(corpus: List[dict], queries: List[dict]) -> List[str]:
    errors = []
    by_key: Dict[str, dict] = {}
    for m in corpus:
        key = m.get("key")
        if not key:
            errors.append(f"memory without a key: {m}")
            continue
        if key in by_key:
            errors.append(f"duplicate memory key: {key}")
        by_key[key] = m
        if m.get("type") == "semantic":
            for field in ("text", "category"):
                if not m.get(field):
                    errors.append(f"{key}: semantic memory needs '{field}'")
        elif m.get("type") == "procedural":
            for field in ("name", "description", "steps"):
                if not m.get(field):
                    errors.append(f"{key}: procedural memory needs '{field}'")
        else:
            errors.append(f"{key}: type must be semantic or procedural")
        if not isinstance(m.get("days_ago"), (int, float)):
            errors.append(f"{key}: needs a numeric days_ago")

    for m in corpus:
        if m.get("status") == "superseded":
            new = m.get("superseded_by")
            if new not in by_key:
                errors.append(f"{m['key']}: superseded_by '{new}' is not a memory")
            elif by_key[new].get("status") == "superseded":
                errors.append(f"{m['key']}: superseded by '{new}', which is itself superseded")

    seen_ids = set()
    for q in queries:
        qid = q.get("id", "?")
        if qid in seen_ids:
            errors.append(f"duplicate query id: {qid}")
        seen_ids.add(qid)
        if not q.get("query"):
            errors.append(f"{qid}: empty query")
        if q.get("kind") not in KINDS:
            errors.append(f"{qid}: kind must be one of {', '.join(KINDS)}")
        if not q.get("relevant"):
            errors.append(f"{qid}: needs at least one relevant memory")
        for key in q.get("relevant", []):
            if key not in by_key:
                errors.append(f"{qid}: relevant '{key}' is not a memory")
            elif by_key[key].get("status") == "superseded":
                errors.append(f"{qid}: relevant '{key}' is superseded and can never be retrieved")
        for key in q.get("forbidden", []):
            if key not in by_key:
                errors.append(f"{qid}: forbidden '{key}' is not a memory")
            elif by_key[key].get("status") != "superseded":
                errors.append(f"{qid}: forbidden '{key}' is not superseded")
    return errors


def memory_content(m: dict) -> str:
    """The text Ember embeds for a memory, built the same way MemoryStore does."""
    if m["type"] == "semantic":
        return m["text"]
    steps = " → ".join(m["steps"])
    return f"{m['name']}: {m['description']}. Steps: {steps}"


# --------------------------------------------------------------------------
# Database
# --------------------------------------------------------------------------

def point_at_eval_db() -> None:
    """Swap POSTGRES_URL for the eval database, creating it if needed.

    Must run before anything imports `database`, which reads the URL at import.
    """
    from dotenv import load_dotenv
    from sqlalchemy.engine import make_url
    import psycopg

    load_dotenv(BACKEND / ".env")
    if not os.environ.get("POSTGRES_URL"):
        sys.exit("POSTGRES_URL is not set. Run inside `nix develop`, or set it in backend/.env.")

    url = make_url(os.environ["POSTGRES_URL"])
    admin = url.set(drivername="postgresql", database="postgres")
    with psycopg.connect(admin.render_as_string(hide_password=False), autocommit=True) as conn:
        exists = conn.execute("SELECT 1 FROM pg_database WHERE datname = %s", (EVAL_DB,)).fetchone()
        if not exists:
            conn.execute(f'CREATE DATABASE "{EVAL_DB}"')
    os.environ["POSTGRES_URL"] = url.set(database=EVAL_DB).render_as_string(hide_password=False)


class EmbeddingCache:
    """Embeddings keyed by model, input type and text, kept on disk.

    The eval corpus never changes between runs, so neither do its embeddings;
    paying for them once keeps reruns free and their numbers comparable.
    """

    def __init__(self, path: Path, model: str):
        self.path = path
        self.model = model
        self.data: Dict[str, List[float]] = json.loads(path.read_text()) if path.exists() else {}
        self.fetch_ms: List[float] = []
        self.dirty = False

    def get(self, input_type: str, text: str, fetch: Callable[[str], Optional[List[float]]]) -> List[float]:
        key = hashlib.sha256(f"{self.model}|{input_type}|{text}".encode()).hexdigest()
        if key not in self.data:
            t0 = time.perf_counter()
            vec = fetch(text)
            self.fetch_ms.append((time.perf_counter() - t0) * 1000)
            if vec is None:
                raise RuntimeError(
                    f"the embedding API returned nothing for {text[:50]!r}; "
                    "check NEMOTRON_API_KEY in backend/.env"
                )
            self.data[key] = vec
            self.dirty = True
        return self.data[key]

    def save(self) -> None:
        if self.dirty:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data))
            self.dirty = False


class DecompositionCache:
    """The decomposer's sub-queries per query, kept on disk like the embeddings,
    so a rerun scores the same decompositions and costs no LLM calls. Keyed by
    model and prompt: changing either fetches fresh ones."""

    def __init__(self, path: Path, model: str, prompt: str):
        self.path = path
        self.salt = f"{model}|{hashlib.sha256(prompt.encode()).hexdigest()[:12]}"
        self.data: Dict[str, List[str]] = json.loads(path.read_text()) if path.exists() else {}
        self.fetch_ms: List[float] = []

    def lookup(self, query: str) -> List[str]:
        """Cached sub-queries only, never a fetch: what the timed loop uses."""
        return self.data.get(hashlib.sha256(f"{self.salt}|{query}".encode()).hexdigest(), [])

    def get(self, query: str, fetch: Callable[[str], List[str]], attempts: int = 5) -> List[str]:
        key = hashlib.sha256(f"{self.salt}|{query}".encode()).hexdigest()
        if key not in self.data:
            subs: List[str] = []
            for attempt in range(attempts):
                t0 = time.perf_counter()
                subs = fetch(query)
                if subs:
                    # Only a successful call's latency is the decomposer's;
                    # a 429 that fails fast would make it look quicker.
                    self.fetch_ms.append((time.perf_counter() - t0) * 1000)
                    break
                time.sleep(2 ** attempt)  # NIM rate-limits bursts (429)
            if not subs:
                # Don't cache a failure: it would pin "no decomposition" forever.
                return []
            self.data[key] = subs
            self.path.parent.mkdir(parents=True, exist_ok=True)
            self.path.write_text(json.dumps(self.data, indent=1))
        return self.data[key]


def load_durability() -> Dict[str, str]:
    """Durability labels from label_durability.py, or {} if never generated
    (facts then fall back to their category, as unlabelled production facts do)."""
    path = HERE / "durability_labels.yaml"
    if not path.exists():
        print("no durability_labels.yaml: run `python -m evals.retrieval.label_durability` to create it")
        return {}
    return yaml.safe_load(path.read_text())["labels"]


def load_graph() -> Dict[str, dict]:
    """Entity and relation labels from label_graph.py, or {} if never generated."""
    path = HERE / "graph_labels.yaml"
    if not path.exists():
        print("no graph_labels.yaml: run `python -m evals.retrieval.label_graph` to create it")
        return {}
    return yaml.safe_load(path.read_text())["labels"]


def load_validity() -> Dict[str, str]:
    """Validity hints from label_validity.py, or {} if never generated."""
    path = HERE / "validity_labels.yaml"
    if not path.exists():
        print("no validity_labels.yaml: run `python -m evals.retrieval.label_validity` to create it")
        return {}
    return yaml.safe_load(path.read_text())["hints"]


def seed(corpus: List[dict], cache: EmbeddingCache, embed_passage) -> None:
    """Replace the eval user's memories with the corpus."""
    from database import SessionLocal, SemanticFact, ProceduralWorkflow, MemoryEmbedding, init_db
    import tenancy
    tenancy.set_system()  # the eval user is no signed-in tenant (tenancy.py)
    from agent.memory import resolve_valid_until

    init_db()
    now = datetime.utcnow()
    by_key = {m["key"]: m for m in corpus}
    replaces = {m["superseded_by"]: m["key"] for m in corpus if m.get("status") == "superseded"}
    durability = load_durability()
    validity = load_validity()

    def when(m: dict) -> datetime:
        return now - timedelta(days=m["days_ago"])

    with SessionLocal() as db:
        for model in (MemoryEmbedding, SemanticFact, ProceduralWorkflow):
            db.query(model).filter(model.user_id == EVAL_USER).delete(synchronize_session=False)

        for m in corpus:
            mid = ID_PREFIX + m["key"]
            content = memory_content(m)
            if m["type"] == "semantic":
                superseded = m.get("status") == "superseded"
                db.add(SemanticFact(
                    id=mid,
                    user_id=EVAL_USER,
                    fact=m["text"],
                    category=m["category"],
                    durability=durability.get(m["key"]),
                    # Resolved the way add_semantic does, from when it was learned.
                    valid_until=resolve_valid_until(validity.get(m["key"]), when(m)),
                    valid_until_hint=validity.get(m["key"]) or None,
                    entity="User",
                    confidence=m.get("confidence", 1.0),
                    timestamp=when(m),
                    last_accessed=when(m),
                    created_at=when(m),
                    status="superseded" if superseded else "active",
                    superseded_at=when(by_key[m["superseded_by"]]) if superseded else None,
                    supersedes_id=ID_PREFIX + replaces[m["key"]] if m["key"] in replaces else None,
                    revision_ack=True,
                ))
            else:
                db.add(ProceduralWorkflow(
                    id=mid,
                    user_id=EVAL_USER,
                    name=m["name"],
                    description=m["description"],
                    steps=m["steps"],
                    confidence=m.get("confidence", 1.0),
                    timestamp=when(m),
                    created_at=when(m),
                    enabled=True,
                ))
            db.add(MemoryEmbedding(
                id=f"eval-emb:{m['key']}",
                user_id=EVAL_USER,
                memory_type=m["type"],
                memory_id=mid,
                content=content,
                embedding=cache.get("passage", content, embed_passage),
                created_at=when(m),
            ))
        db.commit()

    # The knowledge graph, built from graph_labels.yaml through the same
    # linking code production uses (agent/entities.py).
    from database import Entity, FactEntity, Relation
    from agent.entities import Index, link_fact
    graph = load_graph()
    with SessionLocal() as db:
        for model in (Relation, FactEntity, Entity):
            db.query(model).filter(model.user_id == EVAL_USER).delete(synchronize_session=False)
        index = Index(db, EVAL_USER)
        for m in corpus:
            label = graph.get(m["key"])
            if m["type"] != "semantic" or not label:
                continue
            fact = db.query(SemanticFact).filter(SemanticFact.id == ID_PREFIX + m["key"]).first()
            link_fact(db, index, fact, label.get("mentions"), label.get("relation"), now)
        db.commit()
    cache.save()


# --------------------------------------------------------------------------
# Retrievers and scoring
# --------------------------------------------------------------------------

def build_retrievers(decompose: Callable[[str], List[str]]) -> Dict[str, Callable[[str, int], List[dict]]]:
    """Every retriever under test. Each takes (query, n) and returns ranked results
    carrying `memory_id`. A new retrieval strategy is one more entry here."""
    from agent.memory import MemoryStore

    return {
        # What the agent uses today: pgvector cosine distance alone.
        "vector": lambda q, n: MemoryStore.search_memories(q, user_id=EVAL_USER, top_k=n),
        # Similarity blended with confidence and recency over a 20-result pool.
        # Default recency: durability decay for stable and slow facts, and a
        # validity window for transient ones (full weight until it ends).
        "weighted": lambda q, n: MemoryStore.search_memories_weighted(
            q, user_id=EVAL_USER, top_k=n, pool_size=max(20, n)
        ),
        # The same blend, with the half-life taken from the fact's category.
        "weighted-category": lambda q, n: MemoryStore.search_memories_weighted(
            q, user_id=EVAL_USER, top_k=n, pool_size=max(20, n), recency="category"
        ),
        # The same blend, with the half-life taken from the extractor's
        # durability label (durability_labels.yaml) instead.
        "weighted-durability": lambda q, n: MemoryStore.search_memories_weighted(
            q, user_id=EVAL_USER, top_k=n, pool_size=max(20, n), recency="durability"
        ),
        # The same blend with the original single recency curve, 1/(1 + days/14).
        "weighted-flat": lambda q, n: MemoryStore.search_memories_weighted(
            q, user_id=EVAL_USER, top_k=n, pool_size=max(20, n), recency="flat"
        ),
        # The default blend, plus facts the question reaches through the
        # knowledge graph: entities it names, or a relation like "my manager".
        "weighted-graph": lambda q, n: MemoryStore.search_memories_weighted(
            q, user_id=EVAL_USER, top_k=n, pool_size=max(20, n), graph=True
        ),
        # The message plus one vector search per fact it needs (LLM-decomposed),
        # fused by reciprocal rank. Decompositions come from the on-disk cache.
        "decomposed": lambda q, n: MemoryStore.search_memories_multi(
            q, user_id=EVAL_USER, top_k=n, decompose=decompose
        ),
    }


def score(q: dict, ranked: List[str]) -> Dict[str, Any]:
    relevant = set(q["relevant"])
    forbidden = set(q.get("forbidden", []))
    top = ranked[:K]
    first = next((i + 1 for i, key in enumerate(ranked[:DEPTH]) if key in relevant), None)
    return {
        "recall": len(relevant & set(top)) / len(relevant),
        "rr": 1.0 / first if first else 0.0,
        "hit1": 1.0 if ranked[:1] and ranked[0] in relevant else 0.0,
        # A superseded belief anywhere in the results is a correctness bug, not
        # a ranking miss, so it's checked at full depth.
        "leaked": sorted(forbidden & set(ranked)),
        "first_relevant_rank": first,
    }


def percentile(values: List[float], p: float) -> float:
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, round(p / 100 * (len(ordered) - 1))))
    return ordered[idx]


def summarize(rows: List[dict]) -> Dict[str, Any]:
    mean = lambda xs: sum(xs) / len(xs) if xs else 0.0
    latencies = [r["ms"] for r in rows]
    by_kind = {}
    for kind in KINDS:
        kind_rows = [r for r in rows if r["kind"] == kind]
        if kind_rows:
            by_kind[kind] = round(mean([r["recall"] for r in kind_rows]), 3)
    return {
        "queries": len(rows),
        f"recall@{K}": round(mean([r["recall"] for r in rows]), 3),
        f"mrr@{DEPTH}": round(mean([r["rr"] for r in rows]), 3),
        "hit@1": round(mean([r["hit1"] for r in rows]), 3),
        "leaks": sum(1 for r in rows if r["leaked"]),
        "p50_ms": round(statistics.median(latencies), 1),
        "p95_ms": round(percentile(latencies, 95), 1),
        f"recall@{K}_by_kind": by_kind,
    }


# --------------------------------------------------------------------------
# Output
# --------------------------------------------------------------------------

def print_report(summaries: Dict[str, dict], results: Dict[str, List[dict]], show_misses: bool) -> None:
    names = list(summaries)
    width = max(10, *(len(n) for n in names))

    print(f"\n{'retriever':<{width}}  recall@{K}  mrr@{DEPTH}  hit@1  leaks  p50 ms  p95 ms")
    for name in names:
        s = summaries[name]
        print(
            f"{name:<{width}}  {s[f'recall@{K}']:>8.3f}  {s[f'mrr@{DEPTH}']:>6.3f}  {s['hit@1']:>5.3f}"
            f"  {s['leaks']:>5}  {s['p50_ms']:>6.1f}  {s['p95_ms']:>6.1f}"
        )

    print(f"\nrecall@{K} by kind")
    print(f"{'kind':<12}" + "".join(f"{n:>{width + 2}}" for n in names))
    for kind in KINDS:
        if kind not in summaries[names[0]][f"recall@{K}_by_kind"]:
            continue
        count = sum(1 for r in results[names[0]] if r["kind"] == kind)
        cells = "".join(f"{summaries[n][f'recall@{K}_by_kind'][kind]:>{width + 2}.3f}" for n in names)
        print(f"{kind + f' ({count})':<12}{cells}")

    if show_misses:
        for name in names:
            misses = [r for r in results[name] if r["recall"] < 1 or r["leaked"]]
            print(f"\n{name}: {len(misses)} queries missed something")
            for r in misses:
                flag = f"  LEAKED {', '.join(r['leaked'])}" if r["leaked"] else ""
                print(f"  {r['id']} [{r['kind']}] {r['query']!r}{flag}")
                print(f"      want {', '.join(r['relevant'])}")
                print(f"      got  {', '.join(r['ranked'][:K]) or '(nothing)'}")


def main() -> int:
    parser = argparse.ArgumentParser(description="Ember retrieval eval")
    parser.add_argument("-r", "--retriever", action="append", help="retriever to run (repeatable); default: all")
    parser.add_argument("--misses", action="store_true", help="list the queries each retriever got wrong")
    parser.add_argument("--check", action="store_true", help="validate corpus.yaml and queries.yaml, then exit")
    parser.add_argument("--queries", default="queries.yaml",
                        help="query file in evals/retrieval/ (queries_heldout.yaml is the held-out multi-fact set)")
    args = parser.parse_args()

    corpus, queries = load_dataset(args.queries)
    errors = validate(corpus, queries)
    if errors:
        print("Dataset problems:", *errors, sep="\n  ")
        return 1
    print(f"dataset {dataset_hash(args.queries)}: {len(corpus)} memories, {len(queries)} queries ({args.queries})")
    if args.check:
        return 0

    point_at_eval_db()
    import agent.memory as memory  # only now: `database` reads POSTGRES_URL on import

    cache = EmbeddingCache(OUT_DIR / "embedding-cache.json", memory.EMBED_MODEL)
    embed_passage = memory.get_embedding
    embed_query = memory.get_query_embedding
    # Route Ember's own embedding calls through the cache, so the retrievers
    # under test run their real code paths but never wait on the API.
    memory.get_query_embedding = lambda text: cache.get("query", text, embed_query)

    print("seeding the eval database...")
    seed(corpus, cache, embed_passage)
    for q in queries:
        cache.get("query", q["query"], embed_query)
    cache.save()
    # Decompose every query up front (cached), and embed the sub-queries, so the
    # timed loop below measures retrieval only, as it does for the others.
    dcache = DecompositionCache(OUT_DIR / "decomposition-cache.json", memory.DECOMPOSE_MODEL, memory.DECOMPOSE_PROMPT)
    retrievers = build_retrievers(dcache.lookup)
    chosen = args.retriever or list(retrievers)
    if "decomposed" in chosen:
        for q in queries:
            for sub in dcache.get(q["query"], memory.decompose_query):
                cache.get("query", sub, embed_query)
        cache.save()
        failed = [q["id"] for q in queries if not dcache.lookup(q["query"])]
        if failed:
            print(f"decomposition failed for {len(failed)} queries ({', '.join(failed)}); they ran undecomposed")
        if dcache.fetch_ms:
            print(f"decomposed {len(dcache.fetch_ms)} new queries with {memory.DECOMPOSE_MODEL}, "
                  f"median {statistics.median(dcache.fetch_ms):.0f} ms, p95 {percentile(dcache.fetch_ms, 95):.0f} ms each")
    if cache.fetch_ms:
        print(f"fetched {len(cache.fetch_ms)} new embeddings, median {statistics.median(cache.fetch_ms):.0f} ms each")

    unknown = [r for r in chosen if r not in retrievers]
    if unknown:
        print(f"unknown retriever(s): {', '.join(unknown)}; available: {', '.join(retrievers)}")
        return 1

    results: Dict[str, List[dict]] = {}
    summaries: Dict[str, dict] = {}
    for name in chosen:
        search = retrievers[name]
        search(queries[0]["query"], DEPTH)  # warm up the connection pool
        rows = []
        for q in queries:
            t0 = time.perf_counter()
            hits = search(q["query"], DEPTH)
            ms = (time.perf_counter() - t0) * 1000
            ranked = [h["memory_id"].removeprefix(ID_PREFIX) for h in hits]
            rows.append({
                "id": q["id"],
                "kind": q["kind"],
                "query": q["query"],
                "relevant": q["relevant"],
                "ranked": ranked,
                "ms": round(ms, 2),
                **score(q, ranked),
            })
        results[name] = rows
        summaries[name] = summarize(rows)

    print_report(summaries, results, args.misses)

    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    out = OUT_DIR / "retrieval" / f"{stamp}.json"
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({
        "dataset": dataset_hash(args.queries),
        "queries_file": args.queries,
        "decompositions": {q["id"]: dcache.lookup(q["query"]) for q in queries} if "decomposed" in chosen else {},
        "embedding_model": memory.EMBED_MODEL,
        "k": K,
        "depth": DEPTH,
        "summary": summaries,
        "queries": results,
    }, indent=2))
    print(f"\nfull results: {out.relative_to(REPO)}")

    # Returning a superseded belief is a bug, whatever the ranking scores say.
    return 1 if any(s["leaks"] for s in summaries.values()) else 0


if __name__ == "__main__":
    sys.exit(main())
