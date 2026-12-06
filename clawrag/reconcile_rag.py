#!/usr/bin/env python3
"""Sicherheitsnetz gegen Drift zwischen Paperless und RAG: entfernt
Qdrant-Punkte fuer Dokumente, die in Paperless nicht mehr aktiv existieren
(geloescht/Papierkorb), aber nicht ueber fix_document.py/--delete gegangen
sind (z. B. Loeschung direkt im Paperless-Web-UI).

Paperless bietet keinen "Dokument geloescht"-Workflow-Trigger -- daher
periodischer Abgleich statt Event-getriebener Sync. Per Cron geplant
(siehe crontab -u klauski), nicht event-basiert.
"""
import asyncio
import logging
import sys
from pathlib import Path

import httpx
from qdrant_client import AsyncQdrantClient
from qdrant_client.models import FieldCondition, Filter, MatchValue

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import known_projects, settings  # noqa: E402

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)
logger = logging.getLogger("reconcile")


async def main() -> None:
    qdrant = AsyncQdrantClient(url=settings.qdrant_url)
    removed_total = 0
    checked_total = 0
    async with httpx.AsyncClient() as client:
        headers = {"Authorization": f"Token {settings.paperless_token}"}
        for project in sorted(known_projects()):
            collection = settings.collection_for(project)
            try:
                await qdrant.get_collection(collection)
            except Exception:
                continue

            doc_ids: set[int] = set()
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

            for did in sorted(doc_ids):
                checked_total += 1
                try:
                    resp = await client.get(
                        f"{settings.paperless_url}/api/documents/{did}/?fields=id",
                        headers=headers,
                        timeout=15,
                    )
                except httpx.HTTPError as exc:
                    logger.warning("Paperless nicht erreichbar fuer Dok %s: %s -- skip", did, exc)
                    continue
                if resp.status_code == 404:
                    await qdrant.delete(
                        collection_name=collection,
                        points_selector=Filter(
                            must=[FieldCondition(key="document_id", match=MatchValue(value=did))]
                        ),
                    )
                    removed_total += 1
                    logger.info(
                        "Projekt '%s': Dokument %s nicht mehr in Paperless -- RAG-Punkte entfernt",
                        project, did,
                    )
    logger.info("Fertig. %s Dokumente geprueft, %s verwaiste entfernt.", checked_total, removed_total)


if __name__ == "__main__":
    asyncio.run(main())
