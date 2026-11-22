"""Migrate `agent.personal_rag_chunks` to vector(1024) and re-embed all Personal & SkinVault chunks with BAAI/bge-m3."""

from __future__ import annotations

import asyncio
import os

from Mojing.rag.embedder import EMBED_DIMS, aembed_texts, vector_literal
from Mojing.storage.postgres_database import PostgresDatabase

PG_DSN = os.getenv("AGENT_POSTGRES_DSN", "postgresql://postgres:123456@127.0.0.1:15432/Mojing")


async def main() -> None:
    db = PostgresDatabase(dsn=PG_DSN)
    await db.connect()
    try:
        async with db.acquire() as conn:
            # Drop old 512-dim HNSW index, alter column to vector(1024), recreate HNSW index.
            await conn.execute("DROP INDEX IF EXISTS agent.idx_personal_rag_embedding_hnsw;")
            await conn.execute(
                f"ALTER TABLE agent.personal_rag_chunks ALTER COLUMN embedding TYPE vector({EMBED_DIMS}) USING NULL;"
            )
            p_rows = await conn.fetch(
                "SELECT chunk_id, section_path, child_content FROM agent.personal_rag_chunks ORDER BY chunk_id;"
            )
            if p_rows:
                p_texts = [f"{r['section_path']} {r['child_content']}".strip() for r in p_rows]
                p_vecs = await aembed_texts(p_texts)
                for r, vec in zip(p_rows, p_vecs):
                    await conn.execute(
                        "UPDATE agent.personal_rag_chunks SET embedding = $2::vector WHERE chunk_id = $1;",
                        r["chunk_id"],
                        vector_literal(vec),
                    )
            await conn.execute(
                "CREATE INDEX IF NOT EXISTS idx_personal_rag_embedding_hnsw "
                "ON agent.personal_rag_chunks USING hnsw (embedding vector_cosine_ops);"
            )

            sv_rows = await conn.fetch(
                "SELECT doc_id, title, content FROM agent.skinvault_rag_chunks ORDER BY doc_id;"
            )
            if sv_rows:
                sv_texts = [f"{r['title']} {r['content']}".strip() for r in sv_rows]
                sv_vecs = await aembed_texts(sv_texts)
                for r, vec in zip(sv_rows, sv_vecs):
                    await conn.execute(
                        "UPDATE agent.skinvault_rag_chunks SET embedding = $2::vector WHERE doc_id = $1;",
                        r["doc_id"],
                        vector_literal(vec),
                    )
            print(f"Re-embedded {len(p_rows)} personal chunks and {len(sv_rows)} skinvault chunks with BAAI/bge-m3 ({EMBED_DIMS}-dim).")
    finally:
        await db.close()


if __name__ == "__main__":
    asyncio.run(main())
