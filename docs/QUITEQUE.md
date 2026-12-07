# ClawRAG gegen QuiteQue

ClawRAG spricht ein OpenAI-kompatibles Backend. In der Zielumgebung ist das
**QuiteQue** (`$OWL_BASE_URL`, OpenAI-kompatibel unter `/v1`), das als
Middleware vor die eigentlichen Modelle (Modell-Backend/Ollama) schaltet.

## Pflicht-Header

QuiteQue verlangt für **Chat- und Embedding-Aufrufe** fünf Header — fehlt
einer, antwortet das Backend mit `HTTP 400`:

| Header              | Bedeutung / Wert in ClawRAG                                   |
|---------------------|---------------------------------------------------------------|
| `X-OwlTrail-User`   | Nutzer, identisch mit `CLAWRAG_AI_USER`                       |
| `X-User`            | Nutzer, identisch mit `CLAWRAG_AI_USER`                       |
| `X-Agent-Tool`      | Aufrufende Komponente, `CLAWRAG_AI_AGENT_TOOL` (Default `clawrag`) |
| `X-Project`         | Projekt, `CLAWRAG_AI_PROJECT` (Default `brain`)               |
| `X-Request-Context` | Zweck des einzelnen Aufrufs (siehe unten)                     |

`_ai_headers(context)` in `clawrag/main.py` setzt alle fünf pro Aufruf.
`X-Request-Context` wird pro Aufruf passend gewählt:

| Aufruf                     | `X-Request-Context` |
|----------------------------|---------------------|
| `embed_texts()`            | `embed`             |
| Query-Rewrite (`rewrite_query_for_retrieval`) | `rewrite` |
| Dokument-Klassifikation (`classify_document`)  | `classify` |
| Antwort-Generierung (`/query`)                | `answer` |

## Modelle (rag.conf)

| Einstellung                  | Default   | Hinweis                                        |
|------------------------------|-----------|------------------------------------------------|
| `CLAWRAG_AI_BASE_URL`        | `…/v1`    | OpenAI-kompatibler Basispfad von QuiteQue      |
| `CLAWRAG_EMBEDDING_MODEL`    | `bge-m3`  | Multilingual, 1024 Dimensionen                 |
| `CLAWRAG_EMBEDDING_DIM`      | `1024`    | muss zur Modell-Dimension passen               |
| `CLAWRAG_CHAT_MODEL`         | —         | Chat-Modell-Id (z.B. `120`)                    |

> Dimension prüfen: `CLAWRAG_EMBEDDING_DIM` muss exakt zur Dimension des
> Embedding-Modells passen, sonst lehnt Qdrant die Punkte ab. Vor dem ersten
> Ingest mit einem leeren Embedding-Call verifizieren (siehe unten).

## Beispiel: Embedding-Dimension prüfen

```bash
OWL="${OWL_BASE_URL:-http://quiteque.example:7077}"
U="${CLAU_QQ_USER:-ccclau}"

curl -s -X POST "$OWL/v1/embeddings" \
  -H "Content-Type: application/json" \
  -H "X-OwlTrail-User: $U" \
  -H "X-User: $U" \
  -H "X-Agent-Tool: clawrag" \
  -H "X-Project: brain" \
  -H "X-Request-Context: embed" \
  -d '{"model":"bge-m3","input":["Prueftext"]}' \
  | python3 -c 'import sys,json; print("dim =", len(json.load(sys.stdin)["data"][0]["embedding"]))'
```

Erwartet: `dim = 1024`. Weicht der Wert ab, `CLAWRAG_EMBEDDING_DIM` in
`rag.conf` entsprechend setzen (nicht raten).

## Beispiel: Chat-Call

```bash
curl -s -X POST "$OWL/v1/chat/completions" \
  -H "Content-Type: application/json" \
  -H "X-OwlTrail-User: $U" \
  -H "X-User: $U" \
  -H "X-Agent-Tool: clawrag" \
  -H "X-Project: brain" \
  -H "X-Request-Context: answer" \
  -d '{"model":"120","messages":[{"role":"user","content":"Hallo"}]}'
```

## Modelle/Status abfragen

```bash
curl -s "$OWL/v1/models" \
  -H "X-OwlTrail-User: $U" -H "X-User: $U" \
  -H "X-Agent-Tool: clawrag" -H "X-Project: brain" \
  -H "X-Request-Context: probe"
```

Das Feld `status` pro Modell zeigt die Erreichbarkeit; `upstream_down` heißt,
dass der jeweilige Upstream gerade nicht nutzbar ist.
