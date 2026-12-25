"""LongMemEval on Ember's memory search.

LongMemEval (Wu et al., ICLR 2025, https://github.com/xiaowu0162/LongMemEval)
gives 500 questions, each with its own chat history of ~50 sessions
(LongMemEval_S, ~115k tokens), and asks questions that need one or more facts
buried in that history: single-session facts, multi-session aggregation,
knowledge updates, temporal reasoning, preferences, and abstention.

This harness puts each question's history into Ember's memory store and runs
Ember's real search code over it:

    prepare   download LongMemEval_S, flatten it to one line per question
    embed     embed every user turn with Ember's embedding model (cached)
    retrieve  seed each history into the eval database and run the retrievers
    qa        answer each question from what a retriever found, then judge it
    report    print the tables

    python -m evals.longmemeval.run prepare
    python -m evals.longmemeval.run embed --limit 100
    python -m evals.longmemeval.run retrieve --limit 100
    python -m evals.longmemeval.run qa -r ember --limit 100
    python -m evals.longmemeval.run report

Run from backend/ inside `nix develop`. Every stage is resumable, and --limit N
takes the first N questions of a fixed order that interleaves the question
types, so any prefix is a stratified sample.

What is measured, and how it maps to the paper:
- Index: one memory per user turn, embedded as Ember embeds a memory. This is
  the paper's turn-level ("round", key = user side) flat index, and the
  corpus ids and evidence labels follow its run_retrieval.py exactly.
- Retrieval metrics are the paper's (eval_utils.py, MIT licence): turn-level
  recall_all@k / ndcg_any@k, and session-level by collapsing turns to their
  session. Abstention questions and questions whose evidence is only on the
  assistant side are left out, as in the paper.
- QA: the reader gets the top turns with the assistant reply that followed
  each (the paper's "user-side key, round value") and the paper's prompt; the
  judge uses the paper's per-type prompts.

Where it differs from the paper:
- The judge is not gpt-4o-2024-08-06 (no OpenAI key here); it is the model in
  LME_JUDGE_MODEL, by default NVIDIA's Nemotron 3 Ultra. Accuracy is therefore
  not directly comparable with published numbers.
- Ember stores extracted facts, not raw turns. Running Ember's LLM extractor
  over ~250k turns is out of reach, so this tests Ember's search and ranking
  over raw user turns, not its extraction.
"""

import argparse
import hashlib
import json
import math
import os
import random
import re
import sqlite3
import sys
import threading
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime
from pathlib import Path
from typing import Callable, Dict, Iterator, List, Optional, Tuple

import numpy as np
import requests

HERE = Path(__file__).resolve().parent
BACKEND = HERE.parents[1]
REPO = BACKEND.parent
OUT = REPO / ".dev" / "evals" / "longmemeval"
DATA_URL = "https://huggingface.co/datasets/xiaowu0162/longmemeval-cleaned/resolve/main/longmemeval_s_cleaned.json"
RAW = OUT / "longmemeval_s_cleaned.json"
PREPARED = OUT / "prepared.jsonl"
CACHE_DB = OUT / "embeddings.sqlite"

DEPTH = 100          # results fetched per question; enough for session@10
KS = [1, 3, 5, 10, 30, 50]
USER_PREFIX = "lme:"

sys.path.insert(0, str(BACKEND))


# --------------------------------------------------------------------------
# prepare
# --------------------------------------------------------------------------

def parse_date(s: str) -> datetime:
    """LongMemEval dates look like '2023/05/20 (Sat) 02:32'."""
    return datetime.strptime(re.sub(r"\s*\(\w+\)\s*", " ", s), "%Y/%m/%d %H:%M")


def stratified_order(items: List[dict], seed: int = 0) -> List[dict]:
    """Shuffle within each question type, then deal the types round-robin in
    proportion to their size, so every prefix has roughly the full mix."""
    rng = random.Random(seed)
    by_type: Dict[str, List[dict]] = defaultdict(list)
    for it in items:
        by_type[it["question_type"]].append(it)
    for v in by_type.values():
        rng.shuffle(v)
    total = len(items)
    taken = Counter()
    out = []
    while len(out) < total:
        # pick the type furthest behind its share
        best = min(
            (t for t in by_type if taken[t] < len(by_type[t])),
            key=lambda t: (taken[t] + 1) / len(by_type[t]),
        )
        out.append(by_type[best][taken[best]])
        taken[best] += 1
    return out


def cmd_prepare(args) -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    if not RAW.exists():
        print(f"downloading {DATA_URL}")
        with requests.get(DATA_URL, stream=True, timeout=120) as r:
            r.raise_for_status()
            tmp = RAW.with_suffix(".part")
            with open(tmp, "wb") as f:
                for chunk in r.iter_content(1 << 20):
                    f.write(chunk)
            tmp.rename(RAW)
    data = json.load(open(RAW))
    with open(PREPARED, "w") as f:
        for order, q in enumerate(stratified_order(data)):
            turns = []
            for sid, date, sess in zip(q["haystack_session_ids"], q["haystack_dates"], q["haystack_sessions"]):
                for i, t in enumerate(sess):
                    if t["role"] != "user":
                        continue
                    # Corpus ids exactly as LongMemEval's run_retrieval.py builds
                    # them: a user turn in an answer session without the answer
                    # is renamed 'noans', so evidence ids are those with 'answer'.
                    cid = f"{sid}_{i + 1}"
                    if "answer" in sid and not t.get("has_answer"):
                        cid = cid.replace("answer", "noans")
                    nxt = sess[i + 1] if i + 1 < len(sess) and sess[i + 1]["role"] == "assistant" else None
                    turns.append({
                        "id": cid,
                        "date": date,
                        "text": t["content"],
                        "reply": nxt["content"] if nxt else "",
                    })
            f.write(json.dumps({
                "order": order,
                "qid": q["question_id"],
                "type": q["question_type"],
                "abstention": "_abs" in q["question_id"],
                "question": q["question"],
                "answer": q["answer"],
                "question_date": q["question_date"],
                "turns": turns,
            }) + "\n")
    print(f"wrote {PREPARED.relative_to(REPO)}: {len(data)} questions")
    return 0


def iter_questions(limit: Optional[int] = None) -> Iterator[dict]:
    if not PREPARED.exists():
        sys.exit("run `prepare` first")
    with open(PREPARED) as f:
        for n, line in enumerate(f):
            if limit is not None and n >= limit:
                return
            yield json.loads(line)


# --------------------------------------------------------------------------
# embed
# --------------------------------------------------------------------------

class VectorCache:
    """Embeddings on disk, keyed by model, input type and the embedded text."""

    def __init__(self, model: str):
        OUT.mkdir(parents=True, exist_ok=True)
        self.model = model
        self.db = sqlite3.connect(CACHE_DB, check_same_thread=False)
        self.db.execute("CREATE TABLE IF NOT EXISTS emb (k TEXT PRIMARY KEY, v BLOB)")
        self.lock = threading.Lock()

    def key(self, kind: str, text: str) -> str:
        return hashlib.sha1(f"{self.model}\0{kind}\0{text}".encode()).hexdigest()

    def get(self, kind: str, text: str) -> Optional[List[float]]:
        with self.lock:
            row = self.db.execute("SELECT v FROM emb WHERE k = ?", (self.key(kind, text),)).fetchone()
        return np.frombuffer(row[0], dtype=np.float32).tolist() if row else None

    def has(self, kind: str, text: str) -> bool:
        with self.lock:
            return self.db.execute("SELECT 1 FROM emb WHERE k = ?", (self.key(kind, text),)).fetchone() is not None

    def put_many(self, kind: str, texts: List[str], vecs: List[List[float]]) -> None:
        with self.lock:
            self.db.executemany(
                "INSERT OR REPLACE INTO emb VALUES (?, ?)",
                [(self.key(kind, t), np.asarray(v, dtype=np.float32).tobytes()) for t, v in zip(texts, vecs)],
            )
            self.db.commit()

    def count(self) -> int:
        return self.db.execute("SELECT COUNT(*) FROM emb").fetchone()[0]


def passage_text(text: str) -> str:
    """What Ember embeds for a memory: embeddings.embed truncates to _MAX_CHARS."""
    import embeddings
    return text[:embeddings._MAX_CHARS]


def ollama_batch(texts: List[str]) -> List[List[float]]:
    """embeddings._ollama for many passages in one request: same model, same
    truncation, no query instruction (passages are embedded as-is)."""
    import embeddings
    r = requests.post(
        f"{embeddings.OLLAMA_URL}/api/embed",
        json={"model": embeddings.EMBED_MODEL, "input": texts, "truncate": True},
        timeout=900,
    )
    r.raise_for_status()
    vecs = r.json()["embeddings"]
    assert all(len(v) == embeddings.EMBED_DIM for v in vecs)
    return vecs


def load_env() -> None:
    from dotenv import load_dotenv
    load_dotenv(BACKEND / ".env")


def cmd_embed(args) -> int:
    load_env()
    import embeddings
    if embeddings.EMBED_PROVIDER != "ollama":
        sys.exit("the embed stage batches through Ollama; set EMBED_PROVIDER=ollama")
    cache = VectorCache(embeddings.EMBED_MODEL)

    # Batched vectors must match what Ember's own embed() returns.
    probe = "I finally adopted a rescue greyhound named Biscuit last weekend."
    a = np.asarray(ollama_batch([passage_text(probe)])[0])
    b = np.asarray(embeddings.embed(probe, "passage"))
    cos = float(a @ b / (np.linalg.norm(a) * np.linalg.norm(b)))
    if cos < 0.999:
        sys.exit(f"batched embedding differs from embeddings.embed (cosine {cos:.5f})")

    todo: List[str] = []
    seen = set()
    questions = 0
    for q in iter_questions(args.limit):
        questions += 1
        for t in q["turns"]:
            p = passage_text(t["text"])
            if p.strip() and p not in seen:
                seen.add(p)
                if not cache.has("passage", p):
                    todo.append(p)
    chars = sum(len(t) for t in todo)
    print(f"{questions} questions, {len(seen)} unique user turns, {len(todo)} to embed ({chars / 1e6:.1f}M chars)")
    # Similar lengths per batch: Ollama pads a batch to its longest text.
    todo.sort(key=len)
    t0 = time.time()
    done_chars = 0
    for i in range(0, len(todo), args.batch):
        batch = todo[i:i + args.batch]
        cache.put_many("passage", batch, ollama_batch(batch))
        done_chars += sum(len(t) for t in batch)
        if (i // args.batch) % 20 == 0 or i + args.batch >= len(todo):
            el = time.time() - t0
            rate = done_chars / el if el else 0
            eta = (chars - done_chars) / rate / 60 if rate else 0
            print(f"  {min(i + args.batch, len(todo))}/{len(todo)} turns, {rate:,.0f} chars/s, ~{eta:.0f} min left", flush=True)
    print(f"cache holds {cache.count()} vectors")
    return 0


# --------------------------------------------------------------------------
# retrieve
# --------------------------------------------------------------------------

# Metrics: LongMemEval's src/retrieval/eval_utils.py (MIT licence, Di Wu 2024),
# with np.asfarray (removed in NumPy 2) replaced by np.asarray(float).

def _dcg(relevances, k):
    relevances = np.asarray(relevances, dtype=float)[:k]
    if relevances.size:
        return relevances[0] + np.sum(relevances[1:] / np.log2(np.arange(2, relevances.size + 1)))
    return 0.0


def _ndcg(rankings, correct_docs, corpus_ids, k=10):
    relevances = [1 if doc_id in correct_docs else 0 for doc_id in corpus_ids]
    sorted_relevances = [relevances[idx] for idx in rankings[:k]]
    ideal_dcg = _dcg(sorted(relevances, reverse=True), k)
    return 0.0 if ideal_dcg == 0 else _dcg(sorted_relevances, k) / ideal_dcg


def evaluate_retrieval(rankings, correct_docs, corpus_ids, k=10):
    recalled = set(corpus_ids[idx] for idx in rankings[:k])
    return (
        float(any(d in recalled for d in correct_docs)),
        float(all(d in recalled for d in correct_docs)),
        _ndcg(rankings, correct_docs, corpus_ids, k),
    )


def evaluate_retrieval_turn2session(rankings, correct_docs, corpus_ids, k=10):
    def strip_turn_id(docid):
        return "_".join(docid.split("_")[:-1])
    correct_docs = list(set(strip_turn_id(x) for x in correct_docs))
    corpus_ids = [strip_turn_id(x) for x in corpus_ids]
    effective_k = k
    unique = set(corpus_ids[idx] for idx in rankings[:effective_k])
    while effective_k <= len(corpus_ids) and len(unique) < k:
        effective_k += 1
        unique = set(corpus_ids[idx] for idx in rankings[:effective_k])
    return evaluate_retrieval(rankings, correct_docs, corpus_ids, k=effective_k)


def metrics_for(ranked_ids: List[str], corpus_ids: List[str]) -> Dict[str, Dict[str, float]]:
    """Score one ranking. Unretrieved turns are appended in corpus order, as
    the paper's functions expect a ranking of the whole corpus."""
    index = {cid: i for i, cid in enumerate(corpus_ids)}
    head = [index[c] for c in ranked_ids if c in index]
    got = set(head)
    rankings = head + [i for i in range(len(corpus_ids)) if i not in got]
    correct = list(set(c for c in corpus_ids if "answer" in c))
    out = {"turn": {}, "session": {}}
    for k in KS:
        ra, rl, nd = evaluate_retrieval(rankings, correct, corpus_ids, k)
        out["turn"].update({f"recall_any@{k}": ra, f"recall_all@{k}": rl, f"ndcg_any@{k}": nd})
        ra, rl, nd = evaluate_retrieval_turn2session(rankings, correct, corpus_ids, k)
        out["session"].update({f"recall_any@{k}": ra, f"recall_all@{k}": rl, f"ndcg_any@{k}": nd})
    return out


_TOKEN = re.compile(r"\w+")


def bm25_rank(query: str, docs: List[str], k1: float = 1.5, b: float = 0.75) -> List[int]:
    """Okapi BM25 (rank_bm25's BM25Okapi defaults), lowercase word tokens."""
    toks = [_TOKEN.findall(d.lower()) for d in docs]
    n = len(toks)
    avgdl = sum(len(t) for t in toks) / max(n, 1)
    df = Counter(w for t in toks for w in set(t))
    idf = {w: math.log((n - c + 0.5) / (c + 0.5) + 1) for w, c in df.items()}
    q = _TOKEN.findall(query.lower())
    scores = []
    for t in toks:
        tf = Counter(t)
        dl = len(t)
        s = sum(idf.get(w, 0) * tf[w] * (k1 + 1) / (tf[w] + k1 * (1 - b + b * dl / avgdl)) for w in q if w in tf)
        scores.append(s)
    return sorted(range(n), key=lambda i: -scores[i])


def results_path(retriever: str) -> Path:
    return OUT / f"retrieval-{retriever}.jsonl"


def done_ids(path: Path) -> set:
    if not path.exists():
        return set()
    return {json.loads(l)["qid"] for l in open(path)}


RETRIEVERS = ["bm25", "vector", "ember"]


def cmd_retrieve(args) -> int:
    load_env()
    from evals.retrieval.run import point_at_eval_db
    point_at_eval_db()
    import agent.memory as memory  # `database` reads POSTGRES_URL on import
    from database import SessionLocal, SemanticFact, MemoryEmbedding, init_db
    import tenancy
    tenancy.set_system()  # benchmark users are no signed-in tenants (tenancy.py)

    init_db()
    cache = VectorCache(memory.EMBED_MODEL)
    real_query = memory.get_query_embedding

    def cached_query(text: str):
        v = cache.get("query", text)
        if v is None:
            v = real_query(text)
            if v is not None:
                cache.put_many("query", [text], [v])
        return v
    memory.get_query_embedding = cached_query

    chosen = args.retriever or RETRIEVERS
    paths = {r: results_path(r) for r in chosen}
    done = {r: done_ids(p) for r, p in paths.items()}
    files = {r: open(p, "a") for r, p in paths.items()}

    ran = skipped = 0
    for q in iter_questions(args.limit):
        if all(q["qid"] in done[r] for r in chosen):
            continue
        texts = [passage_text(t["text"]) for t in q["turns"]]
        vecs = [cache.get("passage", p) if p.strip() else None for p in texts]
        if any(v is None for p, v in zip(texts, vecs) if p.strip()):
            skipped += 1
            continue
        user = USER_PREFIX + q["qid"]
        qdate = parse_date(q["question_date"])
        corpus_ids = [t["id"] for t in q["turns"]]

        needs_db = any(r in ("vector", "ember") and q["qid"] not in done[r] for r in chosen)
        if needs_db:
            with SessionLocal() as db:
                for model in (MemoryEmbedding, SemanticFact):
                    db.query(model).filter(model.user_id == user).delete(synchronize_session=False)
                stored = set()
                for t, p, v in zip(q["turns"], texts, vecs):
                    if v is None:
                        continue  # an empty turn: Ember would store no vector
                    # 13 histories repeat a session verbatim; store each turn once.
                    # Scoring still sees both copies, as the paper's code does.
                    if t["id"] in stored:
                        continue
                    stored.add(t["id"])
                    when = parse_date(t["date"])
                    mid = f"{user}:{t['id']}"
                    db.add(SemanticFact(
                        id=mid, user_id=user, fact=t["text"], category=None, entity="User",
                        confidence=1.0, timestamp=when, last_accessed=when, created_at=when,
                        status="active", revision_ack=True,
                    ))
                    db.add(MemoryEmbedding(
                        id=f"emb:{mid}", user_id=user, memory_type="semantic", memory_id=mid,
                        content=p, embedding=v, created_at=when,
                    ))
                db.commit()

        for r in chosen:
            if q["qid"] in done[r]:
                continue
            t0 = time.perf_counter()
            if r == "bm25":
                ranked = [corpus_ids[i] for i in bm25_rank(q["question"], [t["text"] for t in q["turns"]])[:DEPTH]]
            else:
                # The question is asked on question_date, so that is "now":
                # Ember's as_of makes recency and validity relative to it.
                if r == "vector":
                    hits = memory.MemoryStore.search_memories(q["question"], user_id=user, top_k=DEPTH, as_of=qdate)
                else:
                    hits = memory.MemoryStore.search_memories_weighted(
                        q["question"], user_id=user, top_k=DEPTH, pool_size=DEPTH, as_of=qdate)
                ranked = [h["memory_id"].removeprefix(f"{user}:") for h in hits]
            ms = (time.perf_counter() - t0) * 1000
            files[r].write(json.dumps({
                "qid": q["qid"], "type": q["type"], "abstention": q["abstention"],
                "has_user_evidence": any("answer" in c for c in corpus_ids),
                "ranked": ranked, "ms": round(ms, 1),
                "metrics": metrics_for(ranked, corpus_ids),
            }) + "\n")
            files[r].flush()

        if needs_db:
            with SessionLocal() as db:
                for model in (MemoryEmbedding, SemanticFact):
                    db.query(model).filter(model.user_id == user).delete(synchronize_session=False)
                db.commit()
        ran += 1
        if ran % 25 == 0:
            print(f"  {ran} questions retrieved", flush=True)
    print(f"retrieved {ran} questions" + (f"; {skipped} skipped, not embedded yet" if skipped else ""))
    return 0


# --------------------------------------------------------------------------
# qa
# --------------------------------------------------------------------------

# LongMemEval's src/generation/run_generation.py, no chain-of-note.
READER_PROMPT = (
    "I will give you several history chats between you and a user. Please answer the question "
    "based on the relevant chat history.\n\n\nHistory Chats:\n\n{}\n\nCurrent Date: {}\nQuestion: {}\nAnswer:"
)


def judge_prompt(task: str, question: str, answer: str, response: str, abstention: bool) -> str:
    """LongMemEval's src/evaluation/evaluate_qa.py, verbatim."""
    if abstention:
        template = "I will give you an unanswerable question, an explanation, and a response from a model. Please answer yes if the model correctly identifies the question as unanswerable. The model could say that the information is incomplete, or some other information is given but the asked information is not.\n\nQuestion: {}\n\nExplanation: {}\n\nModel Response: {}\n\nDoes the model correctly identify the question as unanswerable? Answer yes or no only."
    elif task in ("single-session-user", "single-session-assistant", "multi-session"):
        template = "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response contains the correct answer. Otherwise, answer no. If the response is equivalent to the correct answer or contains all the intermediate steps to get the correct answer, you should also answer yes. If the response only contains a subset of the information required by the answer, answer no. \n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."
    elif task == "temporal-reasoning":
        template = "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response contains the correct answer. Otherwise, answer no. If the response is equivalent to the correct answer or contains all the intermediate steps to get the correct answer, you should also answer yes. If the response only contains a subset of the information required by the answer, answer no. In addition, do not penalize off-by-one errors for the number of days. If the question asks for the number of days/weeks/months, etc., and the model makes off-by-one errors (e.g., predicting 19 days when the answer is 18), the model's response is still correct. \n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."
    elif task == "knowledge-update":
        template = "I will give you a question, a correct answer, and a response from a model. Please answer yes if the response contains the correct answer. Otherwise, answer no. If the response contains some previous information along with an updated answer, the response should be considered as correct as long as the updated answer is the required answer.\n\nQuestion: {}\n\nCorrect Answer: {}\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."
    elif task == "single-session-preference":
        template = "I will give you a question, a rubric for desired personalized response, and a response from a model. Please answer yes if the response satisfies the desired response. Otherwise, answer no. The model does not need to reflect all the points in the rubric. The response is correct as long as it recalls and utilizes the user's personal information correctly.\n\nQuestion: {}\n\nRubric: {}\n\nModel Response: {}\n\nIs the model response correct? Answer yes or no only."
    else:
        raise ValueError(task)
    return template.format(question, answer, response)


MAX_REPLY_CHARS = 2000  # per retrieved round; keeps ten rounds well inside the reader's context


def history_string(q: dict, ranked: List[str], topk: int) -> str:
    by_id = {t["id"]: t for t in q["turns"]}
    picked = [by_id[c] for c in ranked[:topk] if c in by_id]
    # Oldest first, so the reader sees the order things happened in.
    picked.sort(key=lambda t: parse_date(t["date"]))
    parts = []
    for i, t in enumerate(picked):
        content = [{"role": "user", "content": t["text"]}]
        if t["reply"]:
            content.append({"role": "assistant", "content": t["reply"][:MAX_REPLY_CHARS]})
        parts.append(f"\n### Session {i + 1}:\nSession Date: {t['date']}\nSession Content:\n{json.dumps(content)}\n")
    return "".join(parts)


def nim_client(key_env: str):
    from openai import OpenAI
    return OpenAI(api_key=os.getenv(key_env), base_url="https://integrate.api.nvidia.com/v1",
                  timeout=float(os.getenv("LME_TIMEOUT", "180")), max_retries=0)


def with_retries(fn: Callable[[], str], attempts: int = 6) -> str:
    for a in range(attempts):
        try:
            return fn()
        except Exception as e:  # rate limits and transient 5xx on NIM
            if a == attempts - 1:
                raise
            time.sleep(min(60, 2 ** a * 3) + random.random())
    raise RuntimeError("unreachable")


def cmd_qa(args) -> int:
    load_env()
    reader_model = os.getenv("LME_READER_MODEL") or os.getenv("INKLING_MODEL", "thinkingmachines/inkling-2-mini")
    reader_key = os.getenv("LME_READER_KEY_ENV", "INKLING_API_KEY")
    judge_model = os.getenv("LME_JUDGE_MODEL") or os.getenv("NEMOTRON_MODEL", "nvidia/nemotron-3-ultra-550b-a55b")
    judge_key = os.getenv("LME_JUDGE_KEY_ENV", "NEMOTRON_API_KEY")
    reader, judge = nim_client(reader_key), nim_client(judge_key)

    rpath = results_path(args.retriever)
    if not rpath.exists():
        sys.exit(f"no retrieval results for {args.retriever}; run `retrieve` first")
    ranked_by = {}
    for l in open(rpath):
        row = json.loads(l)
        ranked_by[row["qid"]] = row["ranked"]

    out = OUT / f"qa-{args.retriever}-top{args.topk}.jsonl"
    done = done_ids(out)
    todo = [q for q in iter_questions(args.limit) if q["qid"] in ranked_by and q["qid"] not in done]
    print(f"QA on {len(todo)} questions: reader {reader_model}, judge {judge_model}, "
          f"top {args.topk} turns from {args.retriever}")
    lock = threading.Lock()
    fout = open(out, "a")

    def one(q: dict) -> None:
        prompt = READER_PROMPT.format(history_string(q, ranked_by[q["qid"]], args.topk), q["question_date"], q["question"])
        extra = {"reasoning_effort": "medium"} if "inkling" in reader_model else {}
        t0 = time.time()
        # A thinking reader spends tokens before it answers: at 4000, three
        # temporal questions ran out mid-thought and returned nothing.
        choice = with_retries(lambda: reader.chat.completions.create(
            model=reader_model, messages=[{"role": "user", "content": prompt}],
            max_tokens=12000, temperature=0, extra_body=extra or None,
        ).choices[0])
        hyp = choice.message.content or ""
        read_s = time.time() - t0
        jp = judge_prompt(q["type"], q["question"], q["answer"], hyp, q["abstention"])
        verdict = with_retries(lambda: judge.chat.completions.create(
            model=judge_model, messages=[{"role": "user", "content": jp}],
            max_tokens=2000, temperature=0,
        ).choices[0].message.content or "")
        # The judge is told to answer yes or no only; take its last yes/no word.
        words = re.findall(r"\b(yes|no)\b", verdict.lower())
        label = bool(words) and words[-1] == "yes"
        with lock:
            fout.write(json.dumps({
                "qid": q["qid"], "type": q["type"], "abstention": q["abstention"],
                "question": q["question"], "answer": q["answer"], "hypothesis": hyp,
                "verdict": verdict.strip()[-200:], "correct": bool(label),
                "reader": reader_model, "judge": judge_model, "read_s": round(read_s, 1),
                "finish_reason": choice.finish_reason,
            }) + "\n")
            fout.flush()

    n = 0
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        for fut in [pool.submit(one, q) for q in todo]:
            try:
                fut.result()
            except Exception as e:
                print(f"  failed: {type(e).__name__}: {str(e)[:160]}")
            n += 1
            if n % 20 == 0:
                print(f"  {n}/{len(todo)} answered", flush=True)
    print(f"wrote {out.relative_to(REPO)}")
    return 0


# --------------------------------------------------------------------------
# report
# --------------------------------------------------------------------------

TYPES = ["single-session-user", "single-session-assistant", "single-session-preference",
         "multi-session", "knowledge-update", "temporal-reasoning"]


def cmd_report(args) -> int:
    print("Retrieval on LongMemEval_S (user-turn index; abstention and assistant-only-evidence questions excluded, as in the paper)\n")
    rows = {}
    for r in RETRIEVERS:
        p = results_path(r)
        if p.exists():
            rows[r] = [json.loads(l) for l in open(p)]
    if rows:
        common = set.intersection(*[{x["qid"] for x in v} for v in rows.values()])
        print(f"{len(common)} questions retrieved by every retriever\n")
        cols = [("session", "recall_all@5"), ("session", "ndcg_any@5"), ("session", "recall_all@10"),
                ("session", "ndcg_any@10"), ("turn", "recall_all@5"), ("turn", "recall_all@10"),
                ("turn", "ndcg_any@10"), ("turn", "recall_all@50")]
        names = [f"{g[0]}:{m.replace('recall_all', 'R').replace('ndcg_any', 'N')}" for g, m in cols]
        print(f"{'retriever':<10} {'n':>4} " + "".join(f"{n:>9}" for n in names) + "  (s = session, t = turn)")
        for r, v in rows.items():
            sc = [x for x in v if x["qid"] in common and not x["abstention"] and x["has_user_evidence"]]
            vals = [np.mean([x["metrics"][g][m] for x in sc]) for g, m in cols]
            ms = np.median([x["ms"] for x in v if x["qid"] in common])
            print(f"{r:<10} {len(sc):>4} " + "".join(f"{val:>9.3f}" for val in vals) + f"  ({ms:.0f} ms median)")
        print("\nsession recall_all@10 by question type")
        print(f"{'type':<28}" + "".join(f"{r:>9}" for r in rows))
        for t in TYPES:
            line = f"{t:<28}"
            for r, v in rows.items():
                sc = [x for x in v if x["qid"] in common and x["type"] == t and not x["abstention"] and x["has_user_evidence"]]
                line += f"{np.mean([x['metrics']['session']['recall_all@10'] for x in sc]) if sc else float('nan'):>9.3f}"
            print(line + f"   (n={len(sc)})")

    qa_files = sorted(OUT.glob("qa-*.jsonl"))
    for p in qa_files:
        v = [json.loads(l) for l in open(p)]
        if not v:
            continue
        print(f"\nQA accuracy, {p.stem} ({len(v)} questions; reader {v[0]['reader']}, judge {v[0]['judge']})")
        print(f"  overall          {np.mean([x['correct'] for x in v]):.3f}")
        for t in TYPES:
            sc = [x for x in v if x["type"] == t and not x["abstention"]]
            if sc:
                print(f"  {t:<27}{np.mean([x['correct'] for x in sc]):.3f}  (n={len(sc)})")
        ab = [x for x in v if x["abstention"]]
        if ab:
            print(f"  {'abstention':<27}{np.mean([x['correct'] for x in ab]):.3f}  (n={len(ab)})")
    return 0


def main() -> int:
    ap = argparse.ArgumentParser(description="LongMemEval_S on Ember's memory search")
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare")
    p = sub.add_parser("embed")
    p.add_argument("--limit", type=int)
    p.add_argument("--batch", type=int, default=16)
    p = sub.add_parser("retrieve")
    p.add_argument("--limit", type=int)
    p.add_argument("-r", "--retriever", action="append", choices=RETRIEVERS)
    p = sub.add_parser("qa")
    p.add_argument("-r", "--retriever", default="ember", choices=RETRIEVERS)
    p.add_argument("--topk", type=int, default=10)
    p.add_argument("--limit", type=int)
    p.add_argument("--workers", type=int, default=4)
    sub.add_parser("report")
    args = ap.parse_args()
    return {"prepare": cmd_prepare, "embed": cmd_embed, "retrieve": cmd_retrieve,
            "qa": cmd_qa, "report": cmd_report}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
