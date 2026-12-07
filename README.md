# witheRAG

Automatisierte Toolchain, die eingehende Dokumente (Scans, PDFs, Office-Dateien)
in [Paperless-ngx](https://github.com/paperless-ngx/paperless-ngx) ablegt und sie
gleichzeitig durchsuchbar per RAG (Retrieval-Augmented Generation) macht -- ohne
manuelle Zwischenschritte. Neue Projekte/Themenordner entstehen einfach durch
einen neuen Unterordner im Consume-Verzeichnis, keine Code- oder
Config-Aenderung noetig.

```
Dokument (PDF/DOCX/ODT/...)
        |
        v  (Ordner "consume/<projekt>/", Mail-Abruf, Web-Upload, API)
+-------------------+
|   Paperless-ngx   |  OCR (Tesseract), Klassifizierung, Tagging,
|  (+ Tika+Gotenberg)|  Office->PDF Konvertierung
+-------------------+
        | Workflow-Webhook "on document added/updated"
        v
+-------------------+
|      ClawRAG      |  FastAPI-Middleware: Chunking, Embedding,
|   (main.py, :8090)|  Dokumenttyp-Klassifikation, Qdrant-Sync
+-------------------+
        |
        v
+-------------------+
|      Qdrant       |  Vektor-DB, eine Collection pro Projekt
|   (paperless_<p>) |  ("paperless_<projektname>")
+-------------------+
        ^
        | /query (Embedding-Suche + LLM-Antwort mit Quellenangaben)
        |
   Chat/Bot/Web-UI
```

## Komponenten

| Komponente | Verzeichnis | Zweck |
|---|---|---|
| Paperless-ngx | `paperless/docker-compose.yml` | Dokumentenverwaltung, OCR, Konsum-Ordner |
| Tika + Gotenberg | (Teil von `paperless/docker-compose.yml`) | Office-Formate (docx/odt/ods/...) -> Text + PDF |
| ClawRAG | `clawrag/` | Middleware Paperless <-> Qdrant, Query-Endpunkt |
| Qdrant | `clawrag/docker-compose.yml` | Vektor-Speicher |

Details zur Funktionsweise: [docs/ARCHITECTURE.md](docs/ARCHITECTURE.md).
Installation: [docs/INSTALL.md](docs/INSTALL.md).
Betrieb (Cronjobs, Backfill, Troubleshooting): [docs/OPERATIONS.md](docs/OPERATIONS.md).

## Kernfunktionen

- **Automatische Projekt-Erkennung**: ein neuer Unterordner in
  `paperless/consume/` wird automatisch zu einem eigenen Paperless-Tag und
  einer eigenen Qdrant-Collection -- ohne Konfigurationsschritt.
- **Office-Format-Support**: docx/doc/xlsx/xls/pptx/ppt/odt/ods/odp/odg/rtf
  werden per Tika (Textextraktion) + Gotenberg (PDF-Rendering via LibreOffice)
  automatisch nutzbar gemacht. HTML wird von Paperless nicht unterstuetzt.
- **Seiten-genaues Zitieren**: Antworten referenzieren `[1]`, `[2]`, ... mit
  Seitenzahl, nicht nur Dokumenttitel.
- **Automatische Klassifikation**: Dokumenttyp + Kurzbeschreibung werden beim
  Indexieren per LLM bestimmt und nach Paperless zurueckgeschrieben.
- **LLM-Query-Rewrite**: kurze/mehrdeutige Anfragen (Abkuerzungen,
  Stichworte) werden vor dem Embedding per LLM in eine stichwortreiche
  Suchanfrage umformuliert -- keine feste Abkuerzungsliste, funktioniert fuer
  beliebige Anfragen. Siehe `rewrite_query_for_retrieval()` in `clawrag/main.py`.
- **Gruppen-/Projekt-Isolation**: `/query` und `/delete` verlangen einen
  `X-Allowed-Project`-Header, der zum angefragten Projekt passen muss (oder
  ein Admin-Secret fuer Dashboards). Verhindert projektuebergreifendes
  Durchsuchen ueber einen falsch konfigurierten Chat/Bot.
- **Selbstheilende Synchronisation**: `reconcile_rag.py` (taeglich per Cron)
  entfernt verwaiste Qdrant-Punkte fuer in Paperless geloeschte Dokumente;
  `backfill_missing.py` (manuell) holt Dokumente nach, die z.B. waehrend
  eines ClawRAG-Ausfalls consumed, aber nie indexiert wurden.

## Lizenz

MIT-Lizenz, siehe [LICENSE](LICENSE). Konfigurationsdateien mit echten
Zugangsdaten (`rag.conf`, `.env`) sind bewusst nicht Teil dieses Repos --
vor dem ersten Start die Platzhalter in den `.example`-Dateien durch eigene
Werte ersetzen.
