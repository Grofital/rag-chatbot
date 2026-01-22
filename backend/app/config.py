import os
from typing import Optional

class Settings:
    PROJECT_NAME: str = "ARTIKLE"
    PROJECT_VERSION: str = "1.0.0"
    
    # API settings
    API_V1_PREFIX: str = "/api/v1"
    
    # Security
    SECRET_KEY: str = os.getenv("SECRET_KEY", "EOEEqBPlwuZRV1nxzPzcRCLFz9K79KMfxoXHSAukVSM")
    ALGORITHM: str = "HS256"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days
    
    # Database
    DATABASE_URL: str = os.getenv("DATABASE_URL", "sqlite:///./pdf_chatbot.db")
    
    # File storage
    UPLOAD_DIR: str = "uploads"
    VECTOR_STORE_DIR: str = "vector_stores"
    
    # AI Model settings (Gemini only)
    LLM_PROVIDER: str = os.getenv("LLM_PROVIDER", "gemini")
    EMBEDDING_PROVIDER: str = os.getenv("EMBEDDING_PROVIDER", "gemini")
    GEMINI_API_KEY: Optional[str] = os.getenv("GEMINI_API_KEY")
    GEMINI_API_BASE: str = os.getenv("GEMINI_API_BASE", "https://generativelanguage.googleapis.com/v1beta")
    GEMINI_LLM_MODEL: str = os.getenv("GEMINI_LLM_MODEL", "gemma-3-27b-it")
    GEMINI_FALLBACK_MODEL: Optional[str] = os.getenv("GEMINI_FALLBACK_MODEL")
    GEMINI_RETRY_MAX: int = int(os.getenv("GEMINI_RETRY_MAX", "3"))
    GEMINI_RETRY_BACKOFF_SECONDS: float = float(os.getenv("GEMINI_RETRY_BACKOFF_SECONDS", "1.5"))
    GEMINI_EMBEDDING_MODEL: str = os.getenv("GEMINI_EMBEDDING_MODEL", "text-embedding-004")
    CHUNK_SIZE: int = int(os.getenv("CHUNK_SIZE", "1600"))
    CHUNK_OVERLAP: int = int(os.getenv("CHUNK_OVERLAP", "100"))
    GEMINI_EMBED_BATCH_SIZE: int = int(os.getenv("GEMINI_EMBED_BATCH_SIZE", "8"))
    GEMINI_EMBED_WORKERS: int = int(os.getenv("GEMINI_EMBED_WORKERS", "4"))
    
    def __init__(self):
        # Create necessary directories
        os.makedirs(self.UPLOAD_DIR, exist_ok=True)
        os.makedirs(self.VECTOR_STORE_DIR, exist_ok=True)

settings = Settings()
