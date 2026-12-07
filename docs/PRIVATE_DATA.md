# Privatdaten-Fundstellen (Vorbereitung öffentliche Veröffentlichung)

Ziel: vor der Veröffentlichung alle privaten Werte aus dem **aktuellen Stand**
und aus der **Git-Historie** entfernen. Diese Liste nennt Fundstelle (Datei:Zeile)
und Art — **ohne Klartext-Geheimnisse**. Keine echten Token/Passwörter sind im
Repo enthalten (Konfiguration nutzt `.example`-Platzhalter); die Fundstellen
betreffen Benutzername, Home-Pfade und interne Komponentennamen.

## Aktueller Stand (working tree, nach Bereinigung)

| Datei:Zeile | Art | Status |
|---|---|---|
| `clawrag/reconcile_rag.py:9` | Benutzername (Cron-User) | entfernt |
| `clawrag/main.py:176` | interner Komponente-/Upstream-Name | verallgemeinert |
| `clawrag/main.py:207` | interner Komponente-/Upstream-Name | verallgemeinert |
| `clawrag/main.py:271` | interner Komponente-/Upstream-Name | verallgemeinert |
| `docs/QUITEQUE.md:5` | interner Komponente-/Upstream-Name | verallgemeinert |
| `docs/INSTALL.md:111,112,131` | `host.docker.internal` (Docker-Konvention) | behalten — kein privater Wert |
| `paperless/docker-compose.yml:41` | `host.docker.internal:host-gateway` (Docker-Konvention) | behalten — kein privater Wert |
| `clawrag/run.sh:12`, `docs/INSTALL.md:90` | `0.0.0.0` (Bind-Adresse) | behalten — Standard |

> `X-OwlTrail-User` ist der **Pflicht-Header-Name** von QuiteQue (kein privater
> Wert) und bleibt in `config.py`, `main.py`, `docs/QUITEQUE.md`.

## Git-Historie (muss vor Veröffentlichung bereinigt werden)

Die folgenden privaten Werte stecken in den Commits `bc3540b` (Initial) und
`0d7d860` (QuiteQue-Anpassung). Sie wurden aus dem aktuellen Stand entfernt,
sind aber noch im Verlauf lesbar:

| Commit | Datei | Art | Bemerkung |
|---|---|---|---|
| `bc3540b` | `clawrag/config.py` | fester Home-Pfad (Benutzer-Verzeichnis) | `RAG_CONF_PATH`, `paperless_consume_dir` |
| `bc3540b` | `clawrag/reconcile_rag.py`, `clawrag/backfill_missing.py` | fester Home-Pfad (sys.path) | `sys.path.insert(0, …)` |
| `bc3540b` | `clawrag/rag.conf.example` | fester Home-Pfad (Consume-Dir) | `CLAWRAG_PAPERLESS_CONSUME_DIR` |
| `bc3540b` | `clawrag/reconcile_rag.py` | Benutzername (Cron-User) | `crontab -u …` |
| `bc3540b` | `docs/INSTALL.md` | Benutzername + Home-Pfad | systemd `User=`, `WorkingDirectory=`, crontab |
| `bc3540b` | `docs/INSTALL.md` | Standard-Credentials `admin:admin` | entfernt in `0d7d860` |
| `0d7d860` | `clawrag/reconcile_rag.py` | Benutzername (Cron-User) | noch im aktuellen Stand, entfernt in diesem Durchgang |

### Empfehlung zur Historie

Da die privaten Werte (Benutzername, Home-Pfade) in der Historie liegen und das
Repo später öffentlich werden soll, reicht ein einfaches Entfernen aus dem
Working Tree **nicht** — sie bleiben im Verlauf. Optionen:

1. **Neuen, bereinigten Initial-Commit** erstellen und die alte Historie nicht
   mitveröffentlichen (einfachster, sicherster Weg).
2. Historie mit `git filter-repo`/`git filter-branch` neu aufbauen — riskanter,
   schreibt alle Commits um.

Kein echter Geheimniswert (Token/Passwort) ist betroffen, daher ist Variante 1
hier angemessen.
