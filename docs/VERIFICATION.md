# Verifikation — Befund 4 und /ingest-Versuch

**Stand: 2026-12-06.** Die beiden Live-Prüfungen konnten in der Arbeitsumgebung
**nicht** ausgeführt werden, weil die Ziele nicht erreichbar sind:

- QuiteQue (`http://192.0.2.13:7077`) → `curl` Connection timed out (kein `OWL_BASE_URL`
  gesetzt, Host antwortet nicht).
- Qdrant `:6333`, Paperless `:8005`, ClawRAG `:8090` → alle DOWN (keine laufenden
  Dienste, kein Docker-Container).

Die Attrappen-Backend-Tests (`clawrag/test_quiteque.py`, 15/15 bestanden) decken
Fix 1–3 ab. Die Live-Prüfungen erfordern einen erreichbaren QuiteQue-Server bzw.
laufende Dienste. Genauere Schritte dazu unten.

## Befund 4 — Embedding-Dimension gegen QuiteQue prüfen

`bge-m3` soll 1024 Dimensionen liefern. Gegen einen erreichbaren QuiteQue:

```bash
OWL="${OWL_BASE_URL:-http://quiteque.example:7077}"
U="${CLAU_QQ_USER:-ccclau}"
curl -s -X POST "$OWL/v1/embeddings" \
  -H "Content-Type: application/json" \
  -H "X-OwlTrail-User: $U" -H "X-User: $U" \
  -H "X-Agent-Tool: clawrag" -H "X-Project: brain" \
  -H "X-Request-Context: embed" \
  -d '{"model":"bge-m3","input":["Prueftext"]}' \
  | python3 -c 'import sys,json; print("dim =", len(json.load(sys.stdin)["data"][0]["embedding"]))'
```

Erwartet: `dim = 1024`. Weicht der Wert ab, `CLAWRAG_EMBEDDING_DIM` in `rag.conf`
entsprechend setzen. **Ergebnis hier: nicht prüfbar (QuiteQue unerreichbar).**

## /ingest-Versuch — Markdown → paperless_brain

Ziel: `POST /ingest` mit einer Markdown-Datei und `project=brain` legt Punkte in
der Qdrant-Collection `paperless_brain` an (Test-Collection, danach löschen).
Voraussetzung: ClawRAG `:8090`, Paperless `:8005`, Qdrant `:6333` laufen und
`CLAWRAG_PAPERLESS_CONSUME_DIR` enthält einen Unterordner `brain` (sonst lehnt
`validate_project` ab).

```bash
# 1) Test-Datei
printf '# Testdokument\n\nDies ist ein Test des /ingest-Flusses.\n' > /tmp/ingest_test.md

# 2) Ingest (project=brain)
curl -s -X POST "http://localhost:8090/ingest" \
  -F "project=brain" -F "file=@/tmp/ingest_test.md;type=text/markdown"

# 3) Punkte in paperless_brain prüfen
curl -s "http://localhost:6333/collections/paperless_brain/points/count?exact=true"

# 4) Test-Collection danach löschen
curl -s -X DELETE "http://localhost:6333/collections/paperless_brain"
```

**Ergebnis hier: nicht ausführbar (alle Dienste DOWN).**
