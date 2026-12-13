import argparse
import asyncio
from pathlib import Path

from sqlalchemy import delete, select

from app.database import async_session_maker, engine
from app.models import Document, DocumentChunk
from app.services.chunker import chunk_markdown
from app.services.embeddings import get_embedding_service

DATA_DIR = Path(__file__).resolve().parent.parent / "data"
SEED_SOURCES: tuple[tuple[Path, str], ...] = (
    (DATA_DIR / "runbooks", "runbook"),
    (DATA_DIR / "postmortems", "postmortem"),
)


def _extract_title(markdown_text: str, fallback: str) -> str:
    for line in markdown_text.splitlines():
        stripped = line.strip()
        if stripped.startswith("# "):
            return stripped[2:].strip()
    return fallback


async def seed_runbooks(*, force: bool = False) -> tuple[int, int]:
    """Seed Markdown runbooks and postmortems into PostgreSQL with embeddings."""
    source_files: list[tuple[Path, str]] = []
    for folder, source_type in SEED_SOURCES:
        if folder.exists():
            for path in sorted(folder.glob("*.md")):
                source_files.append((path, source_type))

    if not source_files:
        print("No Markdown knowledge base files found.")
        return 0, 0

    embedder = await asyncio.to_thread(get_embedding_service)
    inserted = 0
    skipped = 0

    async with async_session_maker() as session:
        for path, source_type in source_files:
            raw_content = path.read_text(encoding="utf-8")
            title = _extract_title(raw_content, path.stem.replace("-", " ").title())

            existing = (
                await session.execute(select(Document).where(Document.title == title))
            ).scalar_one_or_none()

            if existing is not None and existing.status == "READY" and not force:
                skipped += 1
                print(f"[skip] {source_type}: {title}")
                continue

            if existing is not None:
                await session.execute(delete(Document).where(Document.id == existing.id))
                await session.flush()

            chunks = chunk_markdown(raw_content)
            vectors = await embedder.embed_texts([chunk.content for chunk in chunks])

            doc = Document(
                title=title,
                source_type=source_type,
                raw_content=raw_content,
                status="READY",
            )
            session.add(doc)
            await session.flush()

            chunk_rows = [
                DocumentChunk(
                    document_id=doc.id,
                    chunk_index=chunk.chunk_index,
                    section_header=chunk.section_header,
                    content=chunk.content,
                    embedding=vec,
                )
                for chunk, vec in zip(chunks, vectors, strict=True)
            ]
            session.add_all(chunk_rows)
            inserted += 1
            print(f"[seed] {source_type}: {title} ({len(chunk_rows)} chunks)")

        await session.commit()

    return inserted, skipped


async def _main(force: bool) -> None:
    try:
        inserted, skipped = await seed_runbooks(force=force)
        print(f"Done: seeded={inserted}, skipped={skipped}")
    finally:
        await engine.dispose()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description="Seed NightWatch knowledge base documents.")
    parser.add_argument(
        "--force",
        action="store_true",
        help="Re-index existing documents even if already READY.",
    )
    args = parser.parse_args()
    asyncio.run(_main(force=args.force))
