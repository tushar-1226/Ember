"""
Rebuild missing vectors after the embedding model changed.

init_db() empties the vector columns when EMBED_DIM changes; this fills them
back in from the text each row already stores (memory_embeddings.content,
document_chunks.text). Rows that already have a vector are left alone, so it
is safe to rerun after an interruption.

    python reembed.py            # from backend/, with Postgres and the embedding model up
    python reembed.py --dry-run  # count what would be embedded, change nothing
"""

import argparse
import sys
import time

from dotenv import load_dotenv

load_dotenv()

from database import DocumentChunk, MemoryEmbedding, SessionLocal, init_db  # noqa: E402
import tenancy  # noqa: E402

tenancy.set_system()  # an operator tool: every user's rows (tenancy.py)
from embeddings import EMBED_DIM, EMBED_MODEL, EMBED_PROVIDER, embed  # noqa: E402

BATCH = 50


def fill(model, text_attr: str, dry_run: bool) -> tuple[int, int]:
    """Embed every row of `model` with no vector. Returns (done, failed)."""
    done = failed = 0
    with SessionLocal() as db:
        pending = db.query(model.id).filter(model.embedding.is_(None)).count()
        print(f"{model.__tablename__}: {pending} rows without a vector")
        if dry_run or not pending:
            return 0, 0
        t0 = time.perf_counter()
        last_id = ""
        while True:
            rows = (
                db.query(model)
                .filter(model.embedding.is_(None), model.id > last_id)
                .order_by(model.id)
                .limit(BATCH)
                .all()
            )
            if not rows:
                break
            for row in rows:
                vec = embed(getattr(row, text_attr) or "", "passage")
                if vec is None:
                    failed += 1
                else:
                    row.embedding = vec
                    done += 1
            last_id = rows[-1].id
            db.commit()
            print(f"  {done + failed}/{pending}", end="\r", flush=True)
        print(f"  {done} embedded, {failed} failed, {time.perf_counter() - t0:.1f}s")
    return done, failed


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args()

    print(f"embedding with {EMBED_PROVIDER}:{EMBED_MODEL} ({EMBED_DIM} dims)")
    init_db()  # makes sure the columns have the right size first
    failed = 0
    for model, attr in ((MemoryEmbedding, "content"), (DocumentChunk, "text")):
        failed += fill(model, attr, args.dry_run)[1]
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
