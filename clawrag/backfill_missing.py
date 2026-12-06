#!/usr/bin/env python3
"""Findet Dokumente, die in Paperless existieren, aber (noch) keine
Qdrant-Punkte haben -- z.B. weil sie waehrend eines ClawRAG-Ausfalls
consumed wurden und der Index-Webhook dadurch ins Leere lief.

Ruft fuer jedes fehlende Dokument den lokalen /index-Endpunkt auf (genau
der Weg, den Paperless' eigener Workflow-Webhook normalerweise nimmt),
statt die Qdrant-Indizierung hier zu duplizieren.

Manuell laufen lassen, kein Cron -- Gegenstueck zu reconcile_rag.py.
"""
import asyncio
import logging
import sys
from pathlib import Path

import httpx
from qdrant_client import AsyncQdrantClient

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import known_projects, settings  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("backfill")

CLAWRAG_URL = "http://localhost:8090"


async def qdrant_doc_ids(qdrant: AsyncQdrantClient, collection: str) -> set[int]:
    doc_ids: set[int] = set()
    try:
        await qdrant.get_collection(collection)
    except Exception:
        return doc_ids
    offset = None
    while True:
        points, offset = await qdrant.scroll(
            collection_name=collection,
            with_payload=["document_id"],
            with_vectors=False,
            limit=256,
            offset=offset,
        )
        for point in points:
            did = point.payload.get("document_id") if point.payload else None
            if did is not None:
                doc_ids.add(did)
        if offset is None:
            break
    return doc_ids


async def paperless_doc_ids(client: httpx.AsyncClient, headers: dict, project: str) -> set[int]:
    doc_ids: set[int] = set()
    url = f"{settings.paperless_url}/api/documents/?tags__name__iexact={project}&page_size=100&fields=id"
    while url:
        resp = await client.get(url, headers=headers, timeout=15)
        resp.raise_for_status()
        data = resp.json()
        doc_ids.update(r["id"] for r in data["results"])
        url = data.get("next")
    return doc_ids


async def main() -> None:
    dry_run = "--dry-run" in sys.argv
    qdrant = AsyncQdrantClient(url=settings.qdrant_url)
    indexed_total = 0
    failed_total = 0

    async with httpx.AsyncClient() as client:
        paperless_headers = {"Authorization": f"Token {settings.paperless_token}"}
        index_headers = {"X-Webhook-Secret": settings.paperless_webhook_secret} if settings.paperless_webhook_secret else {}

        for project in sorted(known_projects()):
            collection = settings.collection_for(project)
            have = await qdrant_doc_ids(qdrant, collection)
            should_have = await paperless_doc_ids(client, paperless_headers, project)
            missing = sorted(should_have - have)

            if not missing:
                logger.info("Projekt '%s': nichts fehlt (%s Dokumente, alle indiziert).", project, len(should_have))
                continue

            logger.info("Projekt '%s': %s von %s Dokumenten fehlen im RAG: %s",
                        project, len(missing), len(should_have), missing)
            if dry_run:
                continue

            for did in missing:
                try:
                    resp = await client.post(
                        f"{CLAWRAG_URL}/index",
                        json={"document_id": did},
                        headers=index_headers,
                        timeout=120,
                    )
                    if resp.status_code == 200:
                        chunks = resp.json().get("chunks_indexed")
                        logger.info("  Dok %s indiziert (%s Chunks)", did, chunks)
                        indexed_total += 1
                    else:
                        logger.warning("  Dok %s fehlgeschlagen: HTTP %s -- %s", did, resp.status_code, resp.text[:200])
                        failed_total += 1
                except httpx.HTTPError as exc:
                    logger.warning("  Dok %s fehlgeschlagen: %s", did, exc)
                    failed_total += 1

    logger.info("Fertig. %s Dokumente nachindiziert, %s fehlgeschlagen.", indexed_total, failed_total)


if __name__ == "__main__":
    asyncio.run(main())
