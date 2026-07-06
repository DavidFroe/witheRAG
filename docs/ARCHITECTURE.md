# Architektur

## Ueberblick

witheRAG verbindet drei laufende Dienste, die unabhaengig voneinander
deploybar sind:

1. **Paperless-ngx** (Docker, `paperless/docker-compose.yml`) -- ein
   "All-in-one"-Image (`ghcr.io/paperless-ngx/paperless-ngx`), das
   Webserver, Celery-Worker, Celery-Beat und den Consumer als vom
   s6-overlay-Supervisor verwaltete Prozesse in einem einzigen Container
   buendelt. Es gibt keinen separaten "Consumer-Container".
2. **ClawRAG** (`clawrag/main.py`) -- eine eigene FastAPI-Middleware, die
   NICHT Teil von Paperless ist, sondern separat als Python-Prozess
   (`run.sh` -> uvicorn, Port 8090) laeuft.
3. **Qdrant** (Docker, `clawrag/docker-compose.yml`) -- Vektor-Datenbank.

Diese Trennung ist wichtig fuer die Fehlerdiagnose: "Paperless laeuft nicht"
und "ClawRAG laeuft nicht" sind zwei komplett unabhaengige Ausfallmodi mit
unterschiedlichen Symptomen (siehe [OPERATIONS.md](OPERATIONS.md)).

## Datenfluss im Detail

1. Ein Dokument landet in `paperless/consume/<projekt>/` (per Sync-Ordner,
   Mail-Abruf, manuellem Upload im Paperless-UI oder API-Call).
2. Paperless konsumiert es: OCR (Tesseract, `deu`), bei Office-Formaten vorher
   Tika (Textextraktion) + Gotenberg (PDF-Rendering via LibreOffice-Route).
   `PAPERLESS_CONSUMER_SUBDIRS_AS_TAGS=true` sorgt dafuer, dass der
   Unterordnername automatisch als Tag gesetzt wird -- das ist der
   Projekt-Bezeichner, der ueberall sonst wiederverwendet wird.
3. Eine in Paperless konfigurierte **Workflow** ("ClawRAG Auto-Index", Trigger
   auf "Dokument hinzugefuegt/aktualisiert") ruft `POST /index` bei ClawRAG
   auf, mit der Paperless-Dokument-ID im Body.
4. ClawRAG (`index()` in `main.py`):
   - laedt Metadaten + OCR-Text via Paperless-API,
   - loest das Projekt aus den Tags auf (`resolve_project_from_tags`) --
     genau ein Tag muss zu einem bekannten Consume-Unterordner passen,
   - klassifiziert das Dokument einmalig per LLM (Dokumenttyp aus fester
     Taxonomie + Kurzbeschreibung, zurueckgeschrieben nach Paperless als
     `document_type` + Custom Field),
   - laedt die Archiv-PDF und extrahiert Seiten-genauen Text via `pdftotext`
     (Paperless' eigenes `content`-Feld hat keine Seitentrenner mehr),
   - chunked den Text (Default 500 Woerter, 50 Ueberlappung),
   - embedded jeden Chunk (`bge-m3` ueber ein OpenAI-kompatibles Backend),
   - schreibt die Punkte in die Qdrant-Collection `paperless_<projekt>`
     (wird beim ersten Dokument eines neuen Projekts automatisch angelegt).
5. Anfragen laufen ueber `POST /query`:
   - die Nutzeranfrage wird per LLM in eine stichwortreiche Suchanfrage
     umformuliert (`rewrite_query_for_retrieval`, siehe unten),
   - die umformulierte Anfrage wird embedded und gegen die Projekt-Collection
     durchsucht (`top_k` Treffer, Default 10),
   - die Treffer werden zu einem Kontext zusammengesetzt, nummeriert `[1]`,
     `[2]`, ...,
   - ein LLM beantwortet die Frage NUR anhand dieses Kontexts und muss jede
     Aussage mit der passenden Nummer belegen,
   - die Antwort geht zusammen mit einer Quellenliste (Dokument, Seite,
     Kurzbeschreibung) zurueck.

## Projekt-Modell

Ein "Projekt" ist nichts anderes als der Name eines Unterordners in
`CLAWRAG_PAPERLESS_CONSUME_DIR`. `config.known_projects()` scannt dieses
Verzeichnis bei jedem Aufruf neu -- ein neues Projekt entsteht also allein
dadurch, dass irgendwer (z.B. ein Bot, der eine neue Chatgruppe sieht) einen
neuen Unterordner anlegt. Es gibt keine Projektliste, die gepflegt werden
muss. Der Tag-Name in Paperless und der Qdrant-Collection-Suffix sind
identisch mit dem Ordnernamen.

## Query-Rewrite fuer die Suche

Kurze oder abkuerzungslastige Anfragen (z.B. "OLG") tragen fuer
Embedding-Modelle kaum semantisches Signal -- "OLG" landet im Vektorraum
nicht zwangslaeufig in der Naehe von "Oberlandesgericht" im Dokumenttext.

Bewusst NICHT geloest ueber eine feste Abkuerzungs-/Synonymliste: eine
statische Liste deckt immer nur ab, woran man beim Schreiben gedacht hat, und
skaliert nicht auf beliebige Anfragen/Fachgebiete. Stattdessen laeuft vor
jedem Embedding ein LLM-Call (`rewrite_query_for_retrieval`), der die Anfrage
in eine stichwortreiche Suchanfrage umformuliert (Abkuerzungen ausschreiben,
naheliegende Fachbegriffe ergaenzen) -- ohne dabei eine Meta-Frage ("Was
bedeutet OLG?") zu erzeugen, die selbst schlechter embedded als die
Originalanfrage. Kostet ca. 40s zusaetzliche Latenz pro Anfrage (bewusste
Abwaegung: Trefferqualitaet vor Geschwindigkeit bei Rechtsdokumenten-Suche).

## Sicherheitsmodell (Gruppen-/Projekt-Isolation)

`/query` und `/delete` verlangen einen `X-Allowed-Project`-Header. Ein
Bot/Chat-Frontend muss dort das Projekt mitschicken, an das die jeweilige
Gruppe/Session fest gebunden ist -- weicht das vom angefragten `project` im
Body ab, wird mit 403 abgelehnt. Das verhindert, dass eine Chatgruppe versucht,
Dokumente eines anderen (fremden) Projekts abzufragen.

Ein gueltiges `X-Admin-Secret` (aus `CLAWRAG_ADMIN_SECRET`) umgeht diese
Beschraenkung bewusst -- fuer ein zentrales Dashboard, das projektuebergreifend
arbeiten muss. Dieses Secret darf nie an Bot/Chat-Gruppen weitergegeben
werden.

`/delete` akzeptiert alternativ auch das Paperless-Webhook-Secret
(`X-Webhook-Secret`), gedacht fuer einen projektunabhaengigen
Reconciliation-Job.

## Synchronisation Paperless <-> Qdrant

Paperless bietet keinen "Dokument geloescht"-Workflow-Trigger. Zwei Skripte
schliessen die Luecke in beide Richtungen:

- `reconcile_rag.py` (taeglich per Cron): entfernt Qdrant-Punkte fuer
  Dokumente, die in Paperless nicht mehr existieren (z.B. direkt im
  Paperless-UI geloescht, ohne den `/delete`-Endpunkt zu benutzen).
- `backfill_missing.py` (manuell): indiziert Dokumente nach, die in Paperless
  existieren, aber keine Qdrant-Punkte haben (z.B. weil sie waehrend eines
  ClawRAG-Ausfalls consumed wurden und der Webhook ins Leere lief).

Wird ein Dokument ueber ein Frontend geloescht, das sowohl Paperless-Delete
als auch sofortigen Qdrant-Delete auslöst (kein Warten auf den naechtlichen
Cronjob), bleibt die Suche jederzeit konsistent.
