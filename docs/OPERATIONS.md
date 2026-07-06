# Betrieb

## Health-Checks

```bash
curl http://localhost:8005/api/health/          # Paperless
curl http://localhost:8090/health                # ClawRAG
curl http://localhost:6333/collections           # Qdrant
```

Ein "kein Consumer-Worker laeuft"-Verdacht bei Paperless ist praktisch immer
eine Verwechslung: das All-in-one-Image hat KEINEN separaten
Consumer-Container -- Consumer, Celery-Worker, Celery-Beat und Webserver
laufen als vom s6-overlay supervised Prozesse in einem Container. Pruefen:

```bash
docker compose ps                       # nur EIN Service "webserver" erwartet
docker compose logs webserver | tail -50
docker compose exec webserver ps aux    # celeryd/celery beat/granian sichtbar?
```

Ist stattdessen ClawRAG (der separate FastAPI-Prozess, Port 8090) down,
werden Dokumente zwar weiter von Paperless konsumiert (OCR laeuft normal),
aber NICHT in Qdrant indiziert -- die Suche liefert dann fuer neue Dokumente
nichts, obwohl Paperless "gesund" aussieht. Nach einem Neustart von ClawRAG
mit `backfill_missing.py` abgleichen (siehe unten).

## Dokumente nachindizieren (Backfill)

Nach einem ClawRAG-Ausfall koennen Dokumente konsumiert worden sein, ohne
dass der Auto-Index-Webhook sie erreicht hat (weil ClawRAG in dem Moment
nicht lief). Abgleich manuell anstossen:

```bash
cd clawrag && source venv/bin/activate
python3 backfill_missing.py --dry-run   # zeigt nur, was fehlt
python3 backfill_missing.py             # indiziert tatsaechlich nach
```

Bei sehr vielen fehlenden Dokumenten (grosser Batch) kann der `httpx`-Timeout
im Skript (`timeout=120`) fuer einzelne, langsam OCR'te/embeddete Dokumente
zu knapp sein -- ein erneuter `--dry-run`-Lauf zeigt, ob ein als "fehlgeschlagen"
gemeldetes Dokument serverseitig trotzdem durchgelaufen ist.

## Verwaiste RAG-Eintraege entfernen

Laeuft taeglich per Cron (`reconcile_rag.py`, 03:17 Uhr) und entfernt
Qdrant-Punkte fuer Dokumente, die in Paperless nicht mehr existieren (z.B.
direkt im Paperless-UI geloescht, ohne ueber `/delete` zu gehen). Manuell:

```bash
cd clawrag && source venv/bin/activate && python3 reconcile_rag.py
```

Wichtig: zwischen einer Loeschung im Paperless-UI und dem naechsten
Cron-Lauf kann die RAG-Suche fuer bis zu 24h noch Treffer aus dem bereits
geloeschten Dokument liefern (Vektor-Punkte sind ja noch da). Ein Frontend,
das direkt sowohl `paperless_delete_document()` als auch den
`/delete`-Endpunkt (bzw. eine aequivalente Qdrant-Punkte-Loeschung) aufruft,
schliesst diese Luecke sofort statt erst nachts.

## Haeufige Fehlerbilder

**"Unsupported mime type" beim Konsumieren von .docx/.odt/.ods/...**
Tika/Gotenberg fehlen oder sind nicht erreichbar. Pruefen:
```bash
docker compose ps tika gotenberg
docker compose logs webserver | grep -i tika
```
`PAPERLESS_TIKA_ENABLED=1`, `PAPERLESS_TIKA_ENDPOINT`,
`PAPERLESS_TIKA_GOTENBERG_ENDPOINT` muessen in der Paperless-Umgebung gesetzt
sein (siehe `paperless/docker-compose.yml`).

**HTML-Dateien werden abgelehnt**
Von Paperless nicht als eigener Dokumenttyp unterstuetzt (ausser inline in
`.eml`-Mail-Bodies). Falls gebraucht: Gotenberg-Chromium-Route wieder
aktivieren (`--chromium-disable-routes=true` entfernen) und einen
Pre-Konvertierungsschritt HTML->PDF vor den Consume-Ordner schalten --
Paperless selbst bietet dafuer keinen eingebauten Weg.

**`SubprocessOutputError: Ghostscript PDF/A rendering failed`**
Meist ein beschaedigtes/malformed Original-PDF. Betroffene Datei ausserhalb
von Paperless oeffnen/reparieren (z.B. `qpdf --replace-input` oder erneut aus
der Quelle exportieren) und neu einliefern.

**Embeddings/Chat-Anfragen schlagen sporadisch mit 502 fehl**
Das AI-Backend (`CLAWRAG_AI_BASE_URL`) ist bekannt instabil unter Last.
`embed_texts()`/`classify_document()` in `clawrag/main.py` retryen bereits
automatisch mit Backoff (bis zu 4 Versuche) -- haeufen sich die Fehler
trotzdem, Backend-seitige Auslastung pruefen statt ClawRAG-Timeouts weiter
zu erhoehen.

**Query-Antwort ignoriert ein offensichtlich passendes Dokument**
`CLAWRAG_TOP_K` erhoehen (Default 10) und pruefen, ob
`rewrite_query_for_retrieval()` (siehe [ARCHITECTURE.md](ARCHITECTURE.md))
eine sinnvolle Suchanfrage erzeugt -- Log-Zeile
`clawrag.log` zeigt bei Fehlschlag "Query-Rewrite fehlgeschlagen, nutze
Originalfrage".
