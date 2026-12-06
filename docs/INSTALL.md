# Installation

Vorausgesetzt: Docker + Docker Compose, Python 3.11+, `pdftotext` (Paket
`poppler-utils`) auf dem Host, auf dem ClawRAG laeuft.

## 1. Paperless-ngx (+ Tika/Gotenberg)

```bash
cd paperless
cp .env.example .env
# PAPERLESS_SECRET_KEY in .env durch einen zufaelligen Wert ersetzen:
#   openssl rand -hex 32
docker compose up -d
```

`docker-compose.yml` bringt vier Services mit:

- `broker` (Redis), `db` (Postgres) -- Paperless-interne Abhaengigkeiten.
- `gotenberg` -- rendert Office-Dokumente zu PDF (LibreOffice-Route). Die
  Chromium-Route (HTML->PDF) ist bewusst deaktiviert
  (`--chromium-disable-routes=true`), da Paperless HTML ohnehin nicht als
  Dokumenttyp unterstuetzt.
- `tika` -- extrahiert Text aus Office-Formaten fuer Paperless' Parser.
- `webserver` -- das Paperless-ngx All-in-one-Image (Web + Celery-Worker +
  Celery-Beat + Consumer, verwaltet per s6-overlay als ein Container).

Admin-Login danach: Benutzer `admin`, Passwort wie in `docker-compose.yml`
gesetzt (`PAPERLESS_ADMIN_PASSWORD`) -- vor dem ersten Start durch ein
eigenes, starkes Passwort ersetzen und im Paperless-UI unter *Benutzer*
pruefen.

Unterhalb von `paperless/consume/` legt jeder Unterordner automatisch ein
neues "Projekt" an (Tag-Name = Ordnername, siehe
[ARCHITECTURE.md](ARCHITECTURE.md)):

```bash
mkdir -p paperless/consume/mein_erstes_projekt
```

## 2. Qdrant

```bash
cd clawrag
docker compose up -d
```

Persistiert unter `clawrag/qdrant_storage/` (im `.gitignore`).

## 3. ClawRAG

```bash
cd clawrag
python3 -m venv venv
source venv/bin/activate
pip install -r requirements.txt

cp rag.conf.example rag.conf   # liegt standardmaessig neben config.py
# (Pfad ueber Umgebungsvariable CLAWRAG_CONF uebersteuerbar, siehe
# RAG_CONF_PATH in config.py)
# rag.conf mit echten Werten fuellen: Paperless-Token, Webhook-Secret,
# Admin-Secret (z.B. je `openssl rand -hex 32`), AI-Backend-URL/Modelle.

./run.sh start
curl http://localhost:8090/health   # {"status": "ok"}
```

Der Paperless-API-Token kommt aus dem Paperless-UI (Einstellungen -> Konto ->
API-Token) oder per API:

```bash
curl -s -X POST http://localhost:8005/api/token/ \
  -d "username=admin&password=<eigens_passwort>"
```

### systemd-Unit (empfohlen, ueberlebt Reboots)

`run.sh` startet ClawRAG per `nohup` -- ohne systemd-Unit startet der Dienst
nach einem Server-Neustart NICHT automatisch wieder. Beispiel-Unit:

```ini
# /etc/systemd/system/clawrag.service
[Unit]
Description=ClawRAG -- Paperless/Qdrant RAG Middleware
After=network.target docker.service

[Service]
Type=simple
User=<benutzer>
WorkingDirectory=<pfad>/clawrag
ExecStart=<pfad>/clawrag/venv/bin/uvicorn main:app --host 0.0.0.0 --port 8090
Restart=on-failure
RestartSec=5

[Install]
WantedBy=multi-user.target
```

```bash
sudo systemctl daemon-reload
sudo systemctl enable --now clawrag.service
```

## 4. Paperless-Workflow: Auto-Index-Webhook

Damit neu konsumierte Dokumente automatisch an ClawRAG gemeldet werden, im
Paperless-UI unter *Einstellungen -> Workflows* eine neue Workflow anlegen:

- **Trigger**: Typ "Dokument hinzugefuegt/aktualisiert" (`type: 2`), Quellen
  "Consume-Ordner", "API", "Mail-Abruf", "Web-UI" (`sources: [1,2,3,4]`).
- **Aktion**: Typ "Webhook", Konfiguration:
  - URL: `http://host.docker.internal:8090/index` (der Container muss den
    Host erreichen -- daher `extra_hosts: host.docker.internal:host-gateway`
    in `paperless/docker-compose.yml`)
  - Als JSON senden: ja
  - Body: `{"document_id": {{doc_id}}}`
  - Header: `X-Webhook-Secret: <CLAWRAG_PAPERLESS_WEBHOOK_SECRET aus rag.conf>`

Alternativ per API anlegen (Platzhalter durch echte Werte ersetzen):

```bash
curl -s -X POST http://localhost:8005/api/workflows/ \
  -H "Authorization: Token $PAPERLESS_TOKEN" -H "Content-Type: application/json" \
  -d '{
    "name": "ClawRAG Auto-Index",
    "order": 1,
    "enabled": true,
    "triggers": [{"sources": [1,2,3,4], "type": 2}],
    "actions": [{
      "type": 4,
      "webhook": {
        "url": "http://host.docker.internal:8090/index",
        "use_params": false,
        "as_json": true,
        "body": "{\"document_id\": {{doc_id}}}",
        "headers": {"X-Webhook-Secret": "'"$WEBHOOK_SECRET"'"},
        "include_document": false
      }
    }]
  }'
```

## 5. Dokumenttypen + Custom Field fuer die automatische Klassifikation

`clawrag/main.py` schreibt Dokumenttyp + Kurzbeschreibung nach der
Erstindexierung zurueck nach Paperless (`DOCUMENT_TYPE_IDS`,
`KURZBESCHREIBUNG_FIELD_ID`). Einmalig in Paperless anlegen -- Reihenfolge
und IDs muessen mit `DOCUMENT_TYPE_IDS` in `main.py` uebereinstimmen (Default
im Code: Rechnung, Gutachten, Schreiben, Vertrag, Bescheid, Protokoll,
Sonstiges):

```bash
for t in Rechnung Gutachten Schreiben Vertrag Bescheid Protokoll Sonstiges; do
  curl -s -X POST http://localhost:8005/api/document_types/ \
    -H "Authorization: Token $PAPERLESS_TOKEN" -H "Content-Type: application/json" \
    -d "{\"name\": \"$t\"}"
done

curl -s -X POST http://localhost:8005/api/custom_fields/ \
  -H "Authorization: Token $PAPERLESS_TOKEN" -H "Content-Type: application/json" \
  -d '{"name": "Kurzbeschreibung", "data_type": "longtext"}'
```

Vergibt Paperless andere IDs als in `DOCUMENT_TYPE_IDS`/
`KURZBESCHREIBUNG_FIELD_ID` hart kodiert, die IDs in `main.py` entsprechend
anpassen (per `GET /api/document_types/` bzw. `/api/custom_fields/` prüfen).

## 6. Cronjobs

```bash
crontab -e
```

```cron
17 3 * * * cd <pfad>/clawrag && source venv/bin/activate && python3 reconcile_rag.py >> <pfad>/clawrag/reconcile.log 2>&1
```

`backfill_missing.py` ist bewusst NICHT als Cron eingetragen -- manuell
laufen lassen, siehe [OPERATIONS.md](OPERATIONS.md).
