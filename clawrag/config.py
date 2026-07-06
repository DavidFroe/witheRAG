from pathlib import Path

from pydantic_settings import BaseSettings

RAG_CONF_PATH = "/home/klauski/rag.conf"


class Settings(BaseSettings):
    # Paperless-ngx
    paperless_url: str = "http://localhost:8005"
    paperless_token: str = ""
    paperless_webhook_secret: str = ""
    # Projekte = Unterordner dieses Verzeichnisses. Ein neuer Unterordner ist
    # automatisch ein neues Projekt -- siehe project_dirs()/known_projects().
    paperless_consume_dir: str = "/home/klauski/paperless/consume"

    # Qdrant
    qdrant_url: str = "http://localhost:6333"
    qdrant_collection_prefix: str = "paperless"

    def collection_for(self, project: str) -> str:
        return f"{self.qdrant_collection_prefix}_{project}"

    # Remote AI Server (OpenAI-kompatibles Embeddings+Chat-Backend)
    ai_base_url: str = "http://localhost:8081/v1"
    ai_user: str = "changeme"
    embedding_model: str = "bge-m3"
    chat_model: str = "120"
    embedding_dim: int = 1024

    # Chunking
    chunk_size_words: int = 500
    chunk_overlap_words: int = 50

    # Retrieval
    top_k: int = 5

    # Admin-Zugriff (Dashboard): umgeht die Gruppen-Projekt-Bindung bewusst.
    admin_secret: str = ""

    class Config:
        env_file = RAG_CONF_PATH
        env_prefix = "CLAWRAG_"


settings = Settings()


def known_projects() -> set[str]:
    """Projekte = Namen der Unterordner im Paperless-Consume-Verzeichnis.

    Ein neues Projekt entsteht einfach dadurch, dass ein neuer Unterordner
    auftaucht (z.B. weil der Bot eine neue Signalgruppe sieht) -- ohne dass
    hier irgendwas konfiguriert werden muss.
    """
    base = Path(settings.paperless_consume_dir)
    if not base.is_dir():
        return set()
    return {p.name for p in base.iterdir() if p.is_dir() and not p.name.startswith(".")}
