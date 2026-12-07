import asyncio
import hmac
import json
import logging
import uuid
from contextlib import asynccontextmanager
from typing import Optional

import httpx
from fastapi import FastAPI, File, Form, Header, HTTPException, Request, UploadFile
from pydantic import BaseModel, field_validator
from qdrant_client import AsyncQdrantClient
from qdrant_client.http.exceptions import UnexpectedResponse
from qdrant_client.models import (
    Distance,
    FieldCondition,
    Filter,
    MatchValue,
    PointStruct,
    VectorParams,
)

from config import known_projects, settings

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger("clawrag")

qdrant: AsyncQdrantClient | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global qdrant
    qdrant = AsyncQdrantClient(url=settings.qdrant_url)
    yield
    await qdrant.close()


app = FastAPI(title="ClawRAG", lifespan=lifespan)


async def ensure_collection(collection_name: str) -> None:
    """Legt die Collection an, falls sie noch nicht existiert.

    Projekte sind nicht mehr fest in Code/Config hinterlegt -- ein neuer
    Unterordner im Paperless-Consume-Verzeichnis IST ein neues Projekt.
    Damit das ohne manuellen Schritt funktioniert, wird die passende
    Collection beim ersten Dokument automatisch angelegt. Das wird laut
    (WARNING) geloggt, damit ein neues Projekt nicht unbemerkt entsteht.
    """
    collections = await qdrant.get_collections()
    names = {c.name for c in collections.collections}
    if collection_name not in names:
        await qdrant.create_collection(
            collection_name=collection_name,
            vectors_config=VectorParams(
                size=settings.embedding_dim, distance=Distance.COSINE
            ),
        )
        logger.warning(
            "NEUES PROJEKT ERKANNT -- Qdrant-Collection '%s' automatisch angelegt",
            collection_name,
        )


def validate_project(project: str) -> str:
    projects = known_projects()
    if project not in projects:
        raise HTTPException(
            status_code=400,
            detail=f"Unbekanntes Projekt '{project}'. Bekannt (aus {settings.paperless_consume_dir}): {sorted(projects)}",
        )
    return project


def resolve_project_from_tags(tag_names: list[str]) -> str:
    """Projekt = der Tag-Name, der einem existierenden Consume-Unterordner entspricht."""
    matches = sorted(set(tag_names) & known_projects())
    if len(matches) == 1:
        return matches[0]
    if not matches:
        raise HTTPException(
            status_code=422,
            detail=(
                f"Kein Projekt-Tag gefunden. Tags des Dokuments: {sorted(tag_names)}. "
                f"Bekannte Projekte (Unterordner in {settings.paperless_consume_dir}): {sorted(known_projects())}"
            ),
        )
    raise HTTPException(
        status_code=422,
        detail=f"Mehrdeutig -- mehrere Projekt-Tags treffen zu: {matches}",
    )


def check_webhook_secret(secret: Optional[str]) -> None:
    if not settings.paperless_webhook_secret:
        return
    if not secret or not hmac.compare_digest(secret, settings.paperless_webhook_secret):
        raise HTTPException(status_code=401, detail="Ungueltiges oder fehlendes Webhook-Secret")


# --------------------------------------------------------------------------
# Kurze/mehrdeutige Anfragen (Abkuerzungen, Stichworte ohne Satzbau) tragen
# kaum semantisches Signal fuers Embedding -- "OLG" allein landet z.B.
# nirgendwo in der Naehe von "Oberlandesgericht Frankfurt am Main" im
# Dokumenttext. Eine feste Abkuerzungsliste deckt immer nur das ab, woran
# man beim Schreiben gedacht hat -- stattdessen zur Laufzeit per LLM
# umschreiben, das funktioniert fuer beliebige Anfragen, nicht nur bekannte.
# --------------------------------------------------------------------------
async def rewrite_query_for_retrieval(client: httpx.AsyncClient, question: str) -> str:
    prompt = (
        "Du bist die Retrieval-Vorstufe eines RAG-Suchsystems ueber "
        "eingescannte Dokumente (Schreiben, Gerichtsbeschluesse, Rechnungen "
        "etc.). Der Nutzer hat folgende Suchanfrage eingegeben:\n\n"
        f"\"{question}\"\n\n"
        "Formuliere daraus eine Stichwort-Suchanfrage fuer die "
        "Vektorsuche -- KEINE Frage, die selbst beantwortet werden soll "
        "(also NICHT 'Was bedeutet X' oder 'Welche Rolle spielt X'), "
        "sondern eine Aneinanderreihung von Begriffen, wie sie so oder "
        "sinngemaess im gesuchten Dokument vorkommen wuerden: Abkuerzungen "
        "ausgeschrieben, plus naheliegende Synonyme/verwandte Fachbegriffe "
        "(z.B. 'OLG' -> 'Oberlandesgericht Beschwerde Berufung Senat'). "
        "Erfinde keine Fakten (keine Namen, Aktenzeichen o.ae.), die nicht "
        "schon in der Anfrage stehen. Antworte NUR mit den Suchbegriffen, "
        "ohne Anfuehrungszeichen, ohne Erklaerung, ohne Satzzeichen am Ende."
    )
    try:
        rewritten = await chat_complete(client, prompt, context="rewrite")
        rewritten = rewritten.strip().strip('"')
        return rewritten or question
    except Exception:
        logger.warning("Query-Rewrite fehlgeschlagen, nutze Originalfrage", exc_info=True)
        return question


# --------------------------------------------------------------------------
# Schemas
# --------------------------------------------------------------------------
class QueryRequest(BaseModel):
    project: str
    question: str
    filters: Optional[dict] = None
    top_k: Optional[int] = None

    @field_validator("project")
    @classmethod
    def _check_project(cls, v: str) -> str:
        projects = known_projects()
        if v not in projects:
            raise ValueError(f"Unbekanntes Projekt '{v}'. Bekannt: {sorted(projects)}")
        return v


class SourceItem(BaseModel):
    n: int
    document_id: int
    title: Optional[str] = None
    created: Optional[str] = None
    pages: list[str] = []
    document_type: Optional[str] = None
    description: Optional[str] = None


class QueryResponse(BaseModel):
    answer: str
    document_ids: list[int]
    sources: list[SourceItem] = []


class IngestResponse(BaseModel):
    paperless_document_id: int
    chunks_indexed: int


# --------------------------------------------------------------------------
# AI-Server Helpers (Basis-URL -> QuiteQue -> Modell-Backend)
# --------------------------------------------------------------------------
def _ai_headers(context: str = "") -> dict:
    """QuiteQue verlangt fuer Chat- und Embedding-Aufrufe alle fuenf X-Header
    (fehlender Header -> HTTP 400): X-OwlTrail-User, X-User, X-Agent-Tool,
    X-Project, X-Request-Context. `context` kennzeichnet den Zweck des
    Aufrufs (embed/rewrite/classify/answer) und wird als X-Request-Context
    mitgeschickt."""
    headers = {
        "X-OwlTrail-User": settings.ai_user,
        "X-User": settings.ai_user,
        "X-Agent-Tool": settings.ai_agent_tool,
        "X-Project": settings.ai_project,
        "Content-Type": "application/json",
    }
    if context:
        headers["X-Request-Context"] = context
    return headers


EMBED_BATCH_SIZE = 16


EMBED_MAX_RETRIES = 4


async def embed_texts(client: httpx.AsyncClient, texts: list[str]) -> list[list[float]]:
    """In Batches statt allem auf einmal -- bei grossen Dokumenten (z.B.
    Gutachten mit hunderten Chunks) liefert der AI-Server bei einem
    Mammut-Request mit allen Chunks sonst kommentarlos 502 Bad Gateway.

    Die Remote-Kette (Basis-URL -> QuiteQue -> Modell-Backend/Ollama) ist
    bekannt instabil und liefert auch im "gesunden" Zustand gelegentlich
    einzelne
    502er -- pro Batch mit Backoff retryen, statt gleich das ganze Dokument
    als fehlgeschlagen zu werten (wichtig fuer den 201-Dokumente-Backfill,
    wo das sonst staendig Einzelfaelle nochmal anstossen wuerde)."""
    embeddings: list[list[float]] = []
    for start in range(0, len(texts), EMBED_BATCH_SIZE):
        batch = texts[start : start + EMBED_BATCH_SIZE]
        for attempt in range(EMBED_MAX_RETRIES):
            try:
                resp = await client.post(
                    f"{settings.ai_base_url}/embeddings",
                    headers=_ai_headers("embed"),
                    json={"model": settings.embedding_model, "input": batch},
                    # Backend-Team misst bis zu 6.1s pro 1500-Token-Chunk warm,
                    # unter chronisch dichter CPU-Last (PMC-VMs+SJ+B35) auch
                    # 10-20s einzeln -- bei EMBED_BATCH_SIZE=16 Chunks in einem
                    # Request reicht der alte 120s-Timeout nicht mehr (deren
                    # eigener QuiteQue-Hop laeuft jetzt selbst mit 120s).
                    timeout=240,
                )
                resp.raise_for_status()
                break
            except (httpx.HTTPStatusError, httpx.TransportError) as exc:
                if attempt == EMBED_MAX_RETRIES - 1:
                    raise
                wait = 2 ** attempt
                logger.warning(
                    "Embeddings-Batch fehlgeschlagen (Versuch %s/%s): %s -- retry in %ss",
                    attempt + 1, EMBED_MAX_RETRIES, exc, wait,
                )
                await asyncio.sleep(wait)
        data = resp.json()["data"]
        # Reihenfolge der API entspricht der Eingabe-Reihenfolge
        embeddings.extend(item["embedding"] for item in data)
    return embeddings


async def chat_complete(client: httpx.AsyncClient, prompt: str, context: str = "") -> str:
    # settings.chat_model (PA-27B-Thinking) reasoned standardmaessig in einer
    # sichtbaren <think>-Kette, bevor die eigentliche Antwort kommt -- bei
    # RAG-Antworten (Kontext liegt schon fertig vor, reine Extraktion +
    # Zitation) bringt das kaum Mehrwert, kostet aber spuerbar Latenz (in
    # Tests ~9s mit Reasoning vs. ~0.5s ohne). "/no_think" als Text-Praefix
    # wirkte bei diesem Modell NICHT (reasoning_content blieb gleich lang) --
    # was tatsaechlich funktioniert: ein leeres <think></think> als
    # Assistant-Praefix + continue_final_message=true (vom Modell-Server
    # geprueft, nicht nur Doku-Annahme), das laesst die Reasoning-Phase
    # komplett aus statt sie nur zu kuerzen.
    resp = await client.post(
        f"{settings.ai_base_url}/chat/completions",
        headers=_ai_headers(context),
        json={
            "model": settings.chat_model,
            "messages": [
                {"role": "user", "content": prompt},
                {"role": "assistant", "content": "<think>\n\n</think>\n\n"},
            ],
            "continue_final_message": True,
            "add_generation_prompt": False,
        },
        timeout=300,
    )
    resp.raise_for_status()
    # Das Gateway fuegt ": heartbeat\n\n" Kommentarzeilen vor der echten
    # JSON-Antwort ein, wenn das Backend >15s braucht (Cold-Load-Modelle).
    cleaned = "\n".join(
        line for line in resp.text.split("\n") if not line.startswith(":")
    ).strip()
    return json.loads(cleaned)["choices"][0]["message"]["content"]


# --------------------------------------------------------------------------
# Paperless Helpers
# --------------------------------------------------------------------------
def _paperless_headers() -> dict:
    return {"Authorization": f"Token {settings.paperless_token}"}


async def upload_to_paperless(
    client: httpx.AsyncClient, filename: str, content: bytes, content_type: str
) -> int:
    # Paperless OCR't PDFs UND Bilder (JPEG/PNG/TIFF) gleichermassen --
    # echten Content-Type durchreichen statt fest "application/pdf".
    files = {"document": (filename, content, content_type or "application/octet-stream")}
    resp = await client.post(
        f"{settings.paperless_url}/api/documents/post_document/",
        headers=_paperless_headers(),
        files=files,
        timeout=120,
    )
    resp.raise_for_status()
    # post_document gibt eine Task-UUID zurueck, kein Dokument direkt.
    task_id = resp.json()
    return await _resolve_paperless_document_id(client, task_id)


async def _resolve_paperless_document_id(client: httpx.AsyncClient, task_id: str) -> int:
    # Paperless durchlaeuft hier die volle Consume-Pipeline inkl. OCR,
    # bevor der Task auf SUCCESS steht -- das `content`-Feld im Dokument
    # ist danach garantiert mit dem OCR-Text befuellt.
    for _ in range(30):
        resp = await client.get(
            f"{settings.paperless_url}/api/tasks/",
            headers=_paperless_headers(),
            params={"task_id": task_id},
            timeout=30,
        )
        resp.raise_for_status()
        results = resp.json()
        if results:
            status = results[0].get("status")
            if status == "SUCCESS":
                related = results[0].get("related_document")
                if related:
                    return int(related)
            elif status == "FAILURE":
                related = results[0].get("related_document")
                if related:
                    # Duplikat o.ae. -- Dokument existiert bereits, einfach
                    # weiterverwenden statt auf SUCCESS zu warten (kommt nie).
                    return int(related)
                raise HTTPException(
                    status_code=502,
                    detail=f"Paperless-Verarbeitung fehlgeschlagen: {results[0].get('result')}",
                )
        await asyncio.sleep(2)
    raise HTTPException(status_code=504, detail="Paperless-Verarbeitung Timeout")


async def fetch_paperless_metadata(client: httpx.AsyncClient, document_id: int) -> dict:
    resp = await client.get(
        f"{settings.paperless_url}/api/documents/{document_id}/",
        headers=_paperless_headers(),
        timeout=30,
    )
    resp.raise_for_status()
    doc = resp.json()
    return {
        "document_id": document_id,
        "title": doc.get("title"),
        "tags": doc.get("tags", []),
        "created": doc.get("created"),
        "correspondent": doc.get("correspondent"),
        "document_type": doc.get("document_type"),
        "custom_fields": doc.get("custom_fields", []),
        "ocr_text": doc.get("content", ""),
    }


# --------------------------------------------------------------------------
# Dokumenttyp + Kurzbeschreibung (Custom-Field) -- einmal pro Dokument beim
# Indexieren per LLM bestimmt, NICHT vom Antwort-Modell aus dem Fliesstext
# erraten. Feste Taxonomie + Custom-Field-ID, einmalig per Setup-Skript in
# Paperless angelegt (siehe Aufgabenstellung des Frontend-Entwicklers).
# --------------------------------------------------------------------------
DOCUMENT_TYPE_IDS: dict[str, int] = {
    "Rechnung": 1,
    "Gutachten": 2,
    "Schreiben": 3,
    "Vertrag": 4,
    "Bescheid": 5,
    "Protokoll": 6,
    "Sonstiges": 7,
}
KURZBESCHREIBUNG_FIELD_ID = 2  # data_type "longtext" -- "string" hat ein hartes 128-Zeichen-Limit


async def classify_document(client: httpx.AsyncClient, title: str, text: str) -> tuple[str, str]:
    """Ein LLM-Call liefert Dokumenttyp (aus fester Taxonomie) + 1-Satz-
    Kurzbeschreibung -- ein Call statt zwei, beide brauchen ohnehin densel-
    ben Auszug. Faellt bei Parse-Fehlern auf ("Sonstiges", "") zurueck statt
    die Indexierung selbst zu gefaehrden."""
    excerpt = " ".join(text.split()[:500])
    taxonomy = ", ".join(DOCUMENT_TYPE_IDS)
    prompt = (
        "Antworte AUSSCHLIESSLICH mit einem JSON-Objekt, keine Erklaerung, "
        "kein Markdown-Codeblock. Schema: "
        '{"document_type": "<eine der Kategorien>", "description": "<ein Satz>"}.\n'
        f"Kategorien (genau eine davon, exakte Schreibweise): {taxonomy}.\n"
        "description: ein einziger praegnanter Satz, was in DIESEM Dokument "
        "inhaltlich steht (nicht der Dokumenttyp selbst, sondern der Inhalt).\n\n"
        f"Titel: {title}\n\nAuszug:\n{excerpt}"
    )
    # Bei einem transienten Backend-Hickser (siehe embed_texts) wuerde ein
    # Fehlschlag sonst STILL und DAUERHAFT auf ("Sonstiges", "") einfrieren --
    # document_type ist danach gesetzt, also reklassifiziert index_document()
    # nie wieder automatisch. Deshalb hier ebenfalls retryen.
    for attempt in range(EMBED_MAX_RETRIES):
        try:
            raw = await chat_complete(client, prompt, context="classify")
            cleaned = raw.strip()
            if cleaned.startswith("```"):
                cleaned = cleaned.strip("`")
                cleaned = cleaned.partition("\n")[2] if "\n" in cleaned else cleaned
            data = json.loads(cleaned)
            doc_type = data.get("document_type", "Sonstiges")
            if doc_type not in DOCUMENT_TYPE_IDS:
                doc_type = "Sonstiges"
            description = str(data.get("description", "")).strip()
            return doc_type, description
        except Exception as exc:
            if attempt == EMBED_MAX_RETRIES - 1:
                logger.warning("Klassifikation fehlgeschlagen fuer '%s': %s", title, exc)
                return "Sonstiges", ""
            wait = 2 ** attempt
            logger.warning(
                "Klassifikation-Versuch %s/%s fehlgeschlagen fuer '%s': %s -- retry in %ss",
                attempt + 1, EMBED_MAX_RETRIES, title, exc, wait,
            )
            await asyncio.sleep(wait)


async def update_paperless_classification(
    client: httpx.AsyncClient, document_id: int, document_type: str, description: str
) -> None:
    """Schreibt Dokumenttyp + Kurzbeschreibung zurueck nach Paperless. Best
    effort -- ein Fehlschlag hier darf die eigentliche RAG-Indexierung nicht
    verhindern (siehe Aufrufstelle in index_document)."""
    payload: dict = {"document_type": DOCUMENT_TYPE_IDS[document_type]}
    if description:
        payload["custom_fields"] = [
            {"field": KURZBESCHREIBUNG_FIELD_ID, "value": description}
        ]
    resp = await client.patch(
        f"{settings.paperless_url}/api/documents/{document_id}/",
        headers=_paperless_headers(),
        json=payload,
        timeout=30,
    )
    resp.raise_for_status()


async def fetch_tag_names(client: httpx.AsyncClient, tag_ids: list[int]) -> list[str]:
    if not tag_ids:
        return []
    resp = await client.get(
        f"{settings.paperless_url}/api/tags/",
        headers=_paperless_headers(),
        params={"id__in": ",".join(str(t) for t in tag_ids)},
        timeout=30,
    )
    resp.raise_for_status()
    return [t["name"] for t in resp.json().get("results", [])]


# --------------------------------------------------------------------------
# Text Processing
# --------------------------------------------------------------------------
def chunk_text(text: str, size: int, overlap: int) -> list[str]:
    words = text.split()
    if not words:
        return []
    chunks = []
    step = max(size - overlap, 1)
    for start in range(0, len(words), step):
        chunk = words[start : start + size]
        if chunk:
            chunks.append(" ".join(chunk))
        if start + size >= len(words):
            break
    return chunks


async def fetch_paperless_pdf(client: httpx.AsyncClient, document_id: int) -> bytes:
    """Laedt /download/ ohne Parameter -- das liefert bei Paperless die
    Archiv-Version (mit OCR-Textlayer), falls vorhanden, sonst das Original.
    Genau die Version, aus der auch das `content`-Feld stammt."""
    resp = await client.get(
        f"{settings.paperless_url}/api/documents/{document_id}/download/",
        headers=_paperless_headers(),
        timeout=60,
    )
    resp.raise_for_status()
    return resp.content


async def extract_pages_via_pdftotext(pdf_bytes: bytes) -> Optional[list[str]]:
    """Seiten-genauer Text via lokalem `pdftotext` (Form-Feed \\x0c als
    Seitentrenner) -- Paperless' eigenes `content`-Feld entfernt diese
    Trenner beim Speichern, daher reicht es nicht fuer Seiten-Tracking.
    Liefert None, wenn pdftotext fehlschlaegt oder das PDF keinen
    extrahierbaren Textlayer hat (z.B. Bild ohne OCR-Archivversion)."""
    try:
        proc = await asyncio.create_subprocess_exec(
            "pdftotext", "-", "-",
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout, stderr = await asyncio.wait_for(proc.communicate(pdf_bytes), timeout=60)
    except (OSError, asyncio.TimeoutError) as exc:
        logger.warning("pdftotext-Aufruf fehlgeschlagen: %s", exc)
        return None
    if proc.returncode != 0:
        logger.warning(
            "pdftotext exit %s: %s", proc.returncode, stderr.decode(errors="replace")[:200]
        )
        return None
    text = stdout.decode("utf-8", errors="replace")
    pages = text.split("\x0c")
    # pdftotext haengt nach der letzten Seite noch ein abschliessendes \f an
    # -- das erzeugt ein leeres Pseudo-Seiten-Element am Ende.
    if pages and pages[-1].strip() == "":
        pages = pages[:-1]
    if not pages or not any(p.strip() for p in pages):
        return None
    return pages


def chunk_text_with_pages(
    pages: list[str], size: int, overlap: int
) -> list[tuple[str, int, int]]:
    """Wie chunk_text, aber jedes Chunk-Tupel ist (text, page_start, page_end)
    mit 1-basierten Seitennummern -- ein Chunk kann ueber eine Seitengrenze
    hinausgehen, daher Start UND Ende statt nur einer Seitenzahl."""
    all_words: list[str] = []
    word_page: list[int] = []
    for page_num, page_text in enumerate(pages, start=1):
        words = page_text.split()
        all_words.extend(words)
        word_page.extend([page_num] * len(words))

    if not all_words:
        return []

    chunks = []
    step = max(size - overlap, 1)
    for start in range(0, len(all_words), step):
        end = min(start + size, len(all_words))
        chunk_words = all_words[start:end]
        if chunk_words:
            chunks.append((" ".join(chunk_words), word_page[start], word_page[end - 1]))
        if start + size >= len(all_words):
            break
    return chunks


def build_qdrant_filter(filters: Optional[dict]) -> Optional[Filter]:
    if not filters:
        return None
    conditions = [
        FieldCondition(key=key, match=MatchValue(value=value))
        for key, value in filters.items()
    ]
    return Filter(must=conditions)


def point_id_for(document_id: int, chunk_index: int) -> str:
    # Deterministisch statt zufaellig (uuid4) -- ein doppelt zugestellter
    # Webhook oder eine Re-Indexierung ueberschreibt denselben Punkt, statt
    # ihn zu duplizieren.
    return str(uuid.uuid5(uuid.NAMESPACE_URL, f"paperless-doc-{document_id}-chunk-{chunk_index}"))


def _document_type_name(doc_type_id: Optional[int]) -> Optional[str]:
    for name, tid in DOCUMENT_TYPE_IDS.items():
        if tid == doc_type_id:
            return name
    return None


def _kurzbeschreibung_from(custom_fields: list[dict]) -> str:
    for cf in custom_fields:
        if cf.get("field") == KURZBESCHREIBUNG_FIELD_ID:
            return cf.get("value") or ""
    return ""


async def index_document(
    client: httpx.AsyncClient, project: str, document_id: int, metadata: dict, text: str
) -> int:
    collection = settings.collection_for(project)
    await ensure_collection(collection)

    # Dokumenttyp + Kurzbeschreibung: nur EINMAL pro Dokument per LLM
    # bestimmen (bereits klassifiziert = document_type-Feld in Paperless
    # gesetzt) -- jeder Re-Index (z.B. beim Seiten-Tracking-Backfill) soll
    # nicht erneut einen LLM-Call + Paperless-Schreibzugriff ausloesen.
    raw_doc_type = metadata.pop("document_type", None)
    raw_custom_fields = metadata.pop("custom_fields", [])
    doc_type_name = _document_type_name(raw_doc_type)
    description = _kurzbeschreibung_from(raw_custom_fields)
    if doc_type_name is None:
        doc_type_name, description = await classify_document(client, metadata.get("title") or "", text)
        try:
            await update_paperless_classification(client, document_id, doc_type_name, description)
        except httpx.HTTPStatusError as exc:
            logger.warning(
                "Klassifikation konnte nicht nach Paperless zurueckgeschrieben werden (Dok %s): %s",
                document_id, exc,
            )
    metadata["document_type"] = doc_type_name
    metadata["description"] = description

    # Seiten-bewusstes Chunking ist der Normalfall -- nur wenn das PDF keinen
    # extrahierbaren Textlayer hat (Download/pdftotext schlagen fehl), faellt
    # das auf das alte, seitenlose Chunking ueber Paperless' `content`-Feld
    # zurueck, statt das Dokument ganz zu verwerfen.
    chunk_pages: list[tuple[Optional[int], Optional[int]]]
    try:
        pdf_bytes = await fetch_paperless_pdf(client, document_id)
        pages = await extract_pages_via_pdftotext(pdf_bytes)
    except httpx.HTTPStatusError as exc:
        logger.warning(
            "PDF-Download fuer Seiten-Tracking fehlgeschlagen (Dok %s): %s", document_id, exc
        )
        pages = None

    if pages:
        triples = chunk_text_with_pages(pages, settings.chunk_size_words, settings.chunk_overlap_words)
        chunks = [t[0] for t in triples]
        chunk_pages = [(t[1], t[2]) for t in triples]
    else:
        chunks = chunk_text(text, settings.chunk_size_words, settings.chunk_overlap_words)
        chunk_pages = [(None, None)] * len(chunks)

    if not chunks:
        return 0

    # Embeddings ZUERST anfordern -- schlaegt das fehl (z.B. Embedding-Backend
    # down), bleiben die alten Chunks dieses Dokuments unangetastet stehen,
    # statt dass eine fehlgeschlagene Re-Indexierung das Dokument aus dem RAG
    # wirft. Erst nach Erfolg die alten Chunks ersetzen (loeschen+neu
    # schreiben), damit bei weniger Chunks als vorher keine Karteileichen
    # bleiben.
    vectors = await embed_texts(client, chunks)
    await qdrant.delete(
        collection_name=collection,
        points_selector=Filter(
            must=[FieldCondition(key="document_id", match=MatchValue(value=document_id))]
        ),
    )
    points = [
        PointStruct(
            id=point_id_for(document_id, i),
            vector=vector,
            payload={
                **metadata,
                "project": project,
                "chunk_index": i,
                "text": chunk,
                "page_start": chunk_pages[i][0],
                "page_end": chunk_pages[i][1],
            },
        )
        for i, (chunk, vector) in enumerate(zip(chunks, vectors))
    ]
    await qdrant.upsert(collection_name=collection, points=points)
    return len(points)


# --------------------------------------------------------------------------
# Endpoints
# --------------------------------------------------------------------------
@app.post("/ingest", response_model=IngestResponse)
async def ingest(project: str = Form(...), file: UploadFile = File(...)):
    validate_project(project)
    content = await file.read()

    try:
        async with httpx.AsyncClient() as client:
            document_id = await upload_to_paperless(
                client, file.filename, content, file.content_type
            )
            # OCR braucht nach SUCCESS-Status manchmal noch einen Moment um
            # ins `content`-Feld geschrieben zu werden -- kurz nachfassen.
            metadata = await fetch_paperless_metadata(client, document_id)
            for _ in range(5):
                if metadata["ocr_text"].strip():
                    break
                await asyncio.sleep(2)
                metadata = await fetch_paperless_metadata(client, document_id)

            text = metadata.pop("ocr_text")
            chunks_indexed = await index_document(client, project, document_id, metadata, text)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=502, detail=f"Upstream-Fehler: {exc.response.text}"
        ) from exc

    return IngestResponse(paperless_document_id=document_id, chunks_indexed=chunks_indexed)


class IndexRequest(BaseModel):
    document_id: int


class IndexResponse(BaseModel):
    paperless_document_id: int
    project: str
    chunks_indexed: int


class DeleteRequest(BaseModel):
    project: str
    document_id: int

    @field_validator("project")
    @classmethod
    def _check_project(cls, v: str) -> str:
        projects = known_projects()
        if v not in projects:
            raise ValueError(f"Unbekanntes Projekt '{v}'. Bekannt: {sorted(projects)}")
        return v


class DeleteResponse(BaseModel):
    document_id: int
    project: str
    deleted: bool


async def parse_index_body(request: Request) -> IndexRequest:
    """Paperless' Workflow-Webhook (as_json=true, 3.0-Beta) JSON-kodiert den
    gerenderten Body ein zweites Mal -- es kommt also ein JSON-*String* an
    ('"{\\"document_id\\": 74}"'), kein JSON-*Objekt*. Einmal entpacken, falls
    noetig, statt uns auf einen Paperless-Bugfix zu verlassen.
    """
    raw = json.loads(await request.body())
    if isinstance(raw, str):
        raw = json.loads(raw)
    return IndexRequest.model_validate(raw)


@app.post("/index", response_model=IndexResponse)
async def index(
    request: Request, x_webhook_secret: Optional[str] = Header(default=None)
):
    """Wird von Paperless' eigenem Workflow-Webhook aufgerufen, sobald ein
    Dokument fertig verarbeitet wurde -- unabhaengig davon, ob es per UI,
    Mail-Abruf, Consume-Ordner oder direktem API-Call dort gelandet ist.
    Das Projekt wird aus den Paperless-Tags abgeleitet (Subdir-as-Tags), eine
    neue Qdrant-Collection wird bei einem bisher unbekannten Projekt
    automatisch angelegt (siehe ensure_collection).
    """
    check_webhook_secret(x_webhook_secret)
    req = await parse_index_body(request)

    try:
        async with httpx.AsyncClient() as client:
            metadata = await fetch_paperless_metadata(client, req.document_id)
            tag_names = await fetch_tag_names(client, metadata["tags"])
            # Der "Document Added"-Trigger feuert, bevor die
            # Subdir-as-Tags-Zuordnung am Dokument committet ist -- das kann
            # in der 3.0-Beta merklich (>10s) dauern. Bis zu 30s nachfassen,
            # statt vorzeitig mit 422 aufzugeben.
            attempts = 10
            for attempt in range(attempts):
                try:
                    project = resolve_project_from_tags(tag_names)
                    break
                except HTTPException:
                    if attempt == attempts - 1:
                        raise
                    await asyncio.sleep(3)
                    metadata = await fetch_paperless_metadata(client, req.document_id)
                    tag_names = await fetch_tag_names(client, metadata["tags"])

            text = metadata.pop("ocr_text")
            if not text.strip():
                # OCR ggf. noch nicht fertig -- kurz nachfassen statt leer zu indexieren.
                for _ in range(5):
                    await asyncio.sleep(2)
                    fresh = await fetch_paperless_metadata(client, req.document_id)
                    text = fresh["ocr_text"]
                    if text.strip():
                        break

            chunks_indexed = await index_document(client, project, req.document_id, metadata, text)
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=502, detail=f"Upstream-Fehler: {exc.response.text}"
        ) from exc

    return IndexResponse(
        paperless_document_id=req.document_id, project=project, chunks_indexed=chunks_indexed
    )


@app.post("/delete", response_model=DeleteResponse)
async def delete(
    req: DeleteRequest,
    x_allowed_project: Optional[str] = Header(default=None),
    x_admin_secret: Optional[str] = Header(default=None),
    x_webhook_secret: Optional[str] = Header(default=None),
):
    """Entfernt alle Qdrant-Punkte eines Dokuments aus dem RAG, OHNE das
    Dokument selbst in Paperless anzufassen -- fuer den Fall, dass ein
    Dokument in Paperless geloescht/in den Papierkorb verschoben wird und
    dieser Zustand auch im RAG nachvollzogen werden soll. Aufrufer (z.B.
    fix_document.py) ruft das idealerweise VOR dem eigentlichen Paperless-
    Delete auf, solange die Tags des Dokuments noch zur Projekt-Aufloesung
    verfuegbar sind.

    Gleiche Gruppen-Isolation wie /query: ohne gueltiges X-Admin-Secret MUSS
    X-Allowed-Project zum angefragten Projekt passen. Alternativ ist auch
    das Paperless-Webhook-Secret zugelassen (fuer einen kuenftigen
    Reconciliation-Cronjob, der nicht an eine Chat-Gruppe gebunden ist).
    """
    is_admin = bool(settings.admin_secret) and bool(x_admin_secret) and hmac.compare_digest(
        x_admin_secret, settings.admin_secret
    )
    is_webhook = bool(settings.paperless_webhook_secret) and bool(x_webhook_secret) and hmac.compare_digest(
        x_webhook_secret, settings.paperless_webhook_secret
    )
    if not is_admin and not is_webhook:
        if not x_allowed_project:
            raise HTTPException(
                status_code=403,
                detail="Kein X-Allowed-Project-Header -- Zugriff ohne Gruppenbindung abgelehnt.",
            )
        if x_allowed_project != req.project:
            logger.warning(
                "ZUGRIFF VERWEIGERT (delete) -- Anfrage fuer Projekt '%s' mit X-Allowed-Project '%s'",
                req.project, x_allowed_project,
            )
            raise HTTPException(
                status_code=403,
                detail=f"Dieser Chat ist auf Projekt '{req.project}' beschraenkt, nicht '{x_allowed_project}'.",
            )

    collection = settings.collection_for(req.project)
    await ensure_collection(collection)
    await qdrant.delete(
        collection_name=collection,
        points_selector=Filter(
            must=[FieldCondition(key="document_id", match=MatchValue(value=req.document_id))]
        ),
    )
    logger.info("RAG-Punkte fuer Dokument %s (Projekt %s) geloescht", req.document_id, req.project)
    return DeleteResponse(document_id=req.document_id, project=req.project, deleted=True)


@app.post("/query", response_model=QueryResponse)
async def query(
    req: QueryRequest,
    x_allowed_project: Optional[str] = Header(default=None),
    x_admin_secret: Optional[str] = Header(default=None),
):
    # Gruppen-Isolation: der openclaw-Host injiziert pro Chat/Gruppe per
    # resolve_exec_env-Hook das ihr fest zugeordnete Projekt in die Umgebung
    # des Bots; der rag-fragen-Skill-Helper sendet das ungefiltert als Header
    # mit. Ein gueltiges X-Admin-Secret (nur das Dashboard hat es) schaltet
    # die Beschraenkung frei -- jede andere Anfrage MUSS ein passendes
    # X-Allowed-Project mitschicken, sonst wird abgelehnt. Das verhindert
    # auch freihaendige curl-Aufrufe direkt aus dem Bot heraus (ohne den
    # sanktionierten Skill-Helper), die kein Header mitschicken wuerden.
    is_admin = bool(settings.admin_secret) and bool(x_admin_secret) and hmac.compare_digest(
        x_admin_secret, settings.admin_secret
    )
    if not is_admin:
        if not x_allowed_project:
            raise HTTPException(
                status_code=403,
                detail="Kein X-Allowed-Project-Header -- Zugriff ohne Gruppenbindung abgelehnt.",
            )
        if x_allowed_project != req.project:
            logger.warning(
                "ZUGRIFF VERWEIGERT -- Anfrage fuer Projekt '%s' mit X-Allowed-Project '%s'",
                req.project, x_allowed_project,
            )
            raise HTTPException(
                status_code=403,
                detail=f"Dieser Chat ist auf Projekt '{x_allowed_project}' beschraenkt, nicht '{req.project}'.",
            )
    try:
        async with httpx.AsyncClient() as client:
            expanded_question = await rewrite_query_for_retrieval(client, req.question)
            query_vector = (await embed_texts(client, [expanded_question]))[0]

            try:
                hits = await qdrant.search(
                    collection_name=settings.collection_for(req.project),
                    query_vector=query_vector,
                    query_filter=build_qdrant_filter(req.filters),
                    limit=req.top_k or settings.top_k,
                )
            except UnexpectedResponse:
                # Projektordner existiert (validate_project), aber es wurde
                # noch nie etwas indexiert -- keine Collection, kein Fehler.
                hits = []

            if not hits:
                return QueryResponse(
                    answer="Keine relevanten Dokumente gefunden.", document_ids=[]
                )

            # Eine Quellennummer pro eindeutigem Dokument (nicht pro Chunk) --
            # in Reihenfolge des ersten (= relevantesten) Treffers, damit das
            # Modell mit [1], [2], ... zitieren kann und die Nummern fuer den
            # Nutzer stabil denselben Quellen entsprechen.
            sources: list[SourceItem] = []
            doc_to_n: dict[int, int] = {}
            context_blocks = []
            for hit in hits:
                doc_id = hit.payload["document_id"]
                n = doc_to_n.get(doc_id)
                if n is None:
                    n = len(sources) + 1
                    doc_to_n[doc_id] = n
                    sources.append(
                        SourceItem(
                            n=n,
                            document_id=doc_id,
                            title=hit.payload.get("title"),
                            created=hit.payload.get("created"),
                            document_type=hit.payload.get("document_type"),
                            description=hit.payload.get("description"),
                        )
                    )
                page_start = hit.payload.get("page_start")
                page_end = hit.payload.get("page_end")
                if page_start is not None:
                    page_label = str(page_start) if page_start == page_end else f"{page_start}-{page_end}"
                    source = sources[n - 1]
                    if page_label not in source.pages:
                        source.pages.append(page_label)
                context_blocks.append(f"[{n}] ({hit.payload.get('title')}):\n{hit.payload['text']}")
            context = "\n\n---\n\n".join(context_blocks)
            document_ids = sorted(doc_to_n)

            prompt = (
                "Beantworte die folgende Frage ausschliesslich anhand des "
                "gegebenen Kontexts. Wenn die Antwort nicht im Kontext steht, "
                "sag das offen. Jeder Kontext-Abschnitt ist mit einer Nummer "
                "in eckigen Klammern markiert, z.B. [1], [2]. Belege jede "
                "Aussage, die du aus dem Kontext uebernimmst, direkt im Text "
                "mit der passenden Nummer in eckigen Klammern (z.B. 'Simone "
                "hat 95 Euro Miete gezahlt [1].'). Nutze nur Nummern, die "
                "tatsaechlich im Kontext vorkommen, und nur dort, wo die "
                "Aussage auch wirklich aus diesem Abschnitt stammt.\n\n"
                f"Kontext:\n{context}\n\n"
                f"Frage: {expanded_question}"
            )
            answer = await chat_complete(client, prompt, context="answer")
    except httpx.HTTPStatusError as exc:
        raise HTTPException(
            status_code=502, detail=f"Upstream-Fehler: {exc.response.text}"
        ) from exc

    return QueryResponse(answer=answer, document_ids=document_ids, sources=sources)


@app.get("/health")
async def health():
    return {"status": "ok"}
