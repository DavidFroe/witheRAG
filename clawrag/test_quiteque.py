"""Attrappen-Backend-Tests fuer die QuiteQue-Anpassung (Fix 1-3).

Das Attrappen-Backend ist ein minimales FastAPI, das -- wie QuiteQue --
fuer Chat- und Embedding-Aufrufe alle fuenf X-Header verlangt und bei
einem fehlenden Header mit HTTP 400 antwortet. Die Tests laufen die
echte ClawRAG-Logik (main.py) gegen dieses Attrappen durch.

Kein echtes QuiteQue, kein Qdrant, kein Paperless noetig -- laeuft offline:

    venv/bin/python -m pytest test_quiteque.py -v
"""
import asyncio
import os
import re
import sys
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

sys.path.insert(0, str(Path(__file__).resolve().parent))

from config import RAG_CONF_PATH, settings  # noqa: E402
import main as clawrag_main  # noqa: E402

# Die fuenf fuer QuiteQue-Pflicht-Header (AUFTRAG Befund 1).
REQUIRED_HEADERS = (
    "X-OwlTrail-User",
    "X-User",
    "X-Agent-Tool",
    "X-Project",
    "X-Request-Context",
)

# Verbotener Muster-Anteil: dynamisch bauen, damit diese Testdatei selbst
# keinen fixen Benutzerpfad enthaelt (sonst wuerde der eigene Test ihn finden).
_FORBIDDEN_HOME = os.path.join("", "home") + os.sep

# --------------------------------------------------------------------------
# Attrappen-Backend: verhaelt sich wie QuiteQue und lehnt fehlende Pflicht-
# Header mit 400 ab. So wird sichtbar, dass _ai_headers() alle fuenf sendet
# und dass ohne sie der Aufruf scheitern wuerde.
# --------------------------------------------------------------------------
attrappen = FastAPI(title="QuiteQue-Attrappe")
seen_requests: list[dict] = []


def _check_headers(request: Request) -> None:
    missing = [h for h in REQUIRED_HEADERS if not request.headers.get(h)]
    if missing:
        raise HTTPException(
            status_code=400, detail=f"Fehlende Pflicht-Header: {missing}"
        )


@attrappen.post("/embeddings")
async def embeddings(request: Request):
    _check_headers(request)
    seen_requests.append({"path": "/embeddings", "headers": dict(request.headers)})
    payload = await request.json()
    n = len(payload["input"])
    # Deterministischer 1024-dim-Vektor (bge-m3-Dimension).
    vec = [0.01 * i for i in range(1024)]
    return JSONResponse(
        {
            "object": "list",
            "data": [
                {"object": "embedding", "index": i, "embedding": vec}
                for i in range(n)
            ],
            "model": payload.get("model", ""),
        }
    )


@attrappen.post("/chat/completions")
async def chat(request: Request):
    _check_headers(request)
    seen_requests.append({"path": "/chat/completions", "headers": dict(request.headers)})
    return JSONResponse(
        {
            "id": "attrappe",
            "object": "chat.completion",
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": "attrappe-antwort"},
                    "finish_reason": "stop",
                }
            ],
        }
    )


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=attrappen), base_url="http://attrappe")


def _point_settings_at_attrappe():
    """embed_texts()/chat_complete() bauen die URL aus settings.ai_base_url --
    fuer die Attrappe auf http://attrappe zeigen (ohne /v1, da die Attrappen-
    Routen auf /embeddings und /chat/completions liegen)."""
    clawrag_main.settings.ai_base_url = "http://attrappe"


# --------------------------------------------------------------------------
# Fix 1: _ai_headers() sendet alle fuenf Pflicht-Header; Attrappe lehnt
# fehlende Header mit 400 ab.
# --------------------------------------------------------------------------
def test_ai_headers_contains_all_five():
    """_ai_headers() muss alle fuenf Pflicht-Header liefern (Fix 1)."""
    for ctx in ("embed", "rewrite", "classify", "answer"):
        headers = clawrag_main._ai_headers(ctx)
        for h in REQUIRED_HEADERS:
            assert h in headers, f"Header {h} fehlt bei context={ctx}"
        assert headers["X-Request-Context"] == ctx


def test_ai_headers_context_varies():
    """X-Request-Context wird pro Aufruf passend gesetzt (rewrite/classify/answer/embed)."""
    assert clawrag_main._ai_headers("rewrite")["X-Request-Context"] == "rewrite"
    assert clawrag_main._ai_headers("classify")["X-Request-Context"] == "classify"
    assert clawrag_main._ai_headers("answer")["X-Request-Context"] == "answer"
    assert clawrag_main._ai_headers("embed")["X-Request-Context"] == "embed"


def test_ai_headers_user_and_tool():
    """X-OwlTrail-User/X-User = ai_user; X-Agent-Tool = ai_agent_tool; X-Project = ai_project."""
    h = clawrag_main._ai_headers("embed")
    assert h["X-OwlTrail-User"] == settings.ai_user
    assert h["X-User"] == settings.ai_user
    assert h["X-Agent-Tool"] == settings.ai_agent_tool
    assert h["X-Project"] == settings.ai_project


def test_embed_texts_succeeds_against_attrappe():
    """Die echte embed_texts() geht mit den fuenf Headern durch (200)."""
    _point_settings_at_attrappe()

    async def run():
        async with _client() as client:
            vecs = await clawrag_main.embed_texts(client, ["Testtext 1", "Testtext 2"])
        return vecs

    vecs = asyncio.run(run())
    assert len(vecs) == 2
    assert len(vecs[0]) == 1024  # bge-m3-Dimension
    # Attrappe hat den Aufruf mit X-Request-Context=embed erhalten.
    assert any(
        r["path"] == "/embeddings" and r["headers"].get("x-request-context") == "embed"
        for r in seen_requests
    )


def test_chat_complete_succeeds_against_attrappe():
    """Die echte chat_complete() geht mit den fuenf Headern durch (200)."""
    _point_settings_at_attrappe()

    async def run():
        async with _client() as client:
            return await clawrag_main.chat_complete(client, "Hallo", context="answer")

    out = asyncio.run(run())
    assert out == "attrappe-antwort"
    assert any(
        r["path"] == "/chat/completions"
        and r["headers"].get("x-request-context") == "answer"
        for r in seen_requests
    )


@pytest.mark.parametrize("missing", list(REQUIRED_HEADERS))
def test_attrappe_rejects_missing_header_400(missing):
    """Attrappen-Backend lehnt jeden fehlenden Pflicht-Header mit 400 ab --
    genau das Verhalten, das QuiteQue zeigt und das Fix 1 beheben muss."""
    async def run():
        headers = clawrag_main._ai_headers("embed")
        headers.pop(missing)
        async with _client() as client:
            resp = await client.post(
                "/embeddings", headers=headers,
                json={"model": "bge-m3", "input": ["x"]},
            )
        return resp

    resp = asyncio.run(run())
    assert resp.status_code == 400, f"muss 400 sein, wenn {missing} fehlt"


# --------------------------------------------------------------------------
# Fix 2: config.py -- RAG_CONF_PATH via CLAWRAG_CONF / Path(__file__).parent,
# kein fester Benutzerpfad.
# --------------------------------------------------------------------------
def test_config_no_fixed_user_path():
    src = Path(clawrag_main.__file__).parent / "config.py"
    text = src.read_text(encoding="utf-8")
    assert _FORBIDDEN_HOME not in text, "config.py darf keinen festen Benutzerpfad enthalten"
    assert "CLAWRAG_CONF" in text, "config.py muss CLAWRAG_CONF als Umgebungsvariable nutzen"
    assert "__file__" in text, "config.py muss den Dateipfad relativ zu sich selbst ableiten"


def test_config_conf_path_env_override(monkeypatch):
    """CLAWRAG_CONF uebersteuert RAG_CONF_PATH (Fix 2)."""
    monkeypatch.setenv("CLAWRAG_CONF", "/tmp/custom_rag.conf")
    import importlib
    import config as cfg

    importlib.reload(cfg)
    try:
        assert cfg.RAG_CONF_PATH == "/tmp/custom_rag.conf"
    finally:
        # Zuruecksetzen, damit andere Tests den Default nutzen.
        monkeypatch.delenv("CLAWRAG_CONF", raising=False)
        importlib.reload(cfg)


def test_config_default_conf_path_next_to_file():
    """Ohne CLAWRAG_CONF liegt RAG_CONF_PATH neben config.py (kein Benutzerpfad)."""
    assert RAG_CONF_PATH == str(Path(clawrag_main.__file__).parent / "rag.conf")


# --------------------------------------------------------------------------
# Fix 3: reconcile_rag.py / backfill_missing.py -- Pfade via Path(__file__),
# kein fester Benutzerpfad.
# --------------------------------------------------------------------------
def test_reconcile_and_backfill_no_fixed_user_path():
    base = Path(clawrag_main.__file__).parent
    for name in ("reconcile_rag.py", "backfill_missing.py"):
        text = (base / name).read_text(encoding="utf-8")
        assert _FORBIDDEN_HOME not in text, f"{name} darf keinen festen Benutzerpfad enthalten"
        assert "__file__" in text, f"{name} muss Pfade relativ zur Datei ableiten"


def test_no_home_paths_in_any_source():
    """Keine Datei unter clawrag/ darf einen festen Benutzerpfad tragen."""
    base = Path(clawrag_main.__file__).parent
    offenders = []
    for py in base.glob("*.py"):
        if _FORBIDDEN_HOME in py.read_text(encoding="utf-8"):
            offenders.append(py.name)
    assert not offenders, f"fixe Benutzerpfade gefunden in: {offenders}"
