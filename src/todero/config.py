"""Configuration from environment variables with defaults.

Translated from NanoClaw's src/config.ts pattern.
"""

import os
from pathlib import Path


def _env(key: str, default: str = "") -> str:
    return os.environ.get(key, default)


# API keys
OPENAI_API_KEY: str = _env("OPENAI_API_KEY")
TELEGRAM_BOT_TOKEN: str = _env("TELEGRAM_BOT_TOKEN")

# Vespa
VESPA_URL: str = _env("VESPA_URL", "http://vespa:8080")

# WhatsApp
WHATSAPP_ENABLED: bool = _env("WHATSAPP_ENABLED", "false").lower() == "true"

# Paths
DATA_DIR: Path = Path(_env("TODERO_DATA_DIR", "./data"))
DB_PATH: Path = DATA_DIR / "todero.db"
VAULT_SALT_PATH: Path = DATA_DIR / "vault.key"
WHATSAPP_AUTH_DIR: Path = DATA_DIR / "whatsapp_auth"
WHATSAPP_BRIDGE_DIR: Path = Path(__file__).parent / "whatsapp_bridge"
SOUL_DIR: Path = DATA_DIR / "soul"

# Logging
LOG_LEVEL: str = _env("TODERO_LOG_LEVEL", "INFO")

# Agent
MAX_CONCURRENT_AGENTS: int = int(_env("TODERO_MAX_CONCURRENT", "5"))
AGENT_MODEL: str = _env("TODERO_AGENT_MODEL", "gpt-4o")
CONFIRMATION_TIMEOUT_SECONDS: int = 300  # 5 minutes

# Loop detection
LOOP_REPEAT_WARN: int = int(_env("TODERO_LOOP_REPEAT_WARN", "3"))
LOOP_REPEAT_BLOCK: int = int(_env("TODERO_LOOP_REPEAT_BLOCK", "5"))
LOOP_REPEAT_WARN_WRITE: int = int(_env("TODERO_LOOP_REPEAT_WARN_WRITE", "2"))
LOOP_REPEAT_BLOCK_WRITE: int = int(_env("TODERO_LOOP_REPEAT_BLOCK_WRITE", "3"))
LOOP_PINGPONG_WARN: int = int(_env("TODERO_LOOP_PINGPONG_WARN", "2"))
LOOP_PINGPONG_BLOCK: int = int(_env("TODERO_LOOP_PINGPONG_BLOCK", "3"))
LOOP_CIRCUIT_BREAKER: int = int(_env("TODERO_LOOP_CIRCUIT_BREAKER", "15"))

# Result truncation
RESULT_MAX_DATA_CHARS: int = int(_env("TODERO_RESULT_MAX_DATA", "8000"))
RESULT_MAX_ERROR_CHARS: int = int(_env("TODERO_RESULT_MAX_ERROR", "400"))

# Indexing
SYNC_INTERVAL_MINUTES: int = int(_env("TODERO_SYNC_INTERVAL", "10"))
EMBEDDING_MODEL: str = "text-embedding-3-large"
EMBEDDING_DIMENSIONS: int = 3072
LOCAL_SPARSE_MODEL: str = "Qdrant/bm25"

# Gateway
TODERO_MASTER_PASSWORD: str = _env("TODERO_MASTER_PASSWORD")
GATEWAY_PORT: int = int(_env("TODERO_GATEWAY_PORT", "8000"))
GATEWAY_BIND: str = _env("TODERO_GATEWAY_BIND", "0.0.0.0")

# OAuth (flows via gateway routes)
OAUTH_PORT: int = int(_env("TODERO_OAUTH_PORT", "8888"))
OAUTH_BASE_URL: str = _env("TODERO_OAUTH_BASE_URL", "http://localhost:8888")
GOOGLE_CLIENT_ID: str = _env("GOOGLE_CLIENT_ID", "")
GOOGLE_CLIENT_SECRET: str = _env("GOOGLE_CLIENT_SECRET", "")
NOTION_CLIENT_ID: str = _env("NOTION_CLIENT_ID", "")
NOTION_CLIENT_SECRET: str = _env("NOTION_CLIENT_SECRET", "")
GITHUB_CLIENT_ID: str = _env("GITHUB_CLIENT_ID", "")
GITHUB_CLIENT_SECRET: str = _env("GITHUB_CLIENT_SECRET", "")

# Prompt builder
PROMPT_MAX_FILE_CHARS: int = int(_env("TODERO_PROMPT_MAX_FILE_CHARS", "20000"))
PROMPT_MAX_TOTAL_CHARS: int = int(_env("TODERO_PROMPT_MAX_TOTAL_CHARS", "150000"))
TIMEZONE: str = _env("TODERO_TIMEZONE", "UTC")

# Heartbeat
HEARTBEAT_ENABLED: bool = _env("TODERO_HEARTBEAT_ENABLED", "false").lower() == "true"
HEARTBEAT_INTERVAL_MINUTES: int = int(_env("TODERO_HEARTBEAT_INTERVAL", "30"))
HEARTBEAT_ACTIVE_START: str = _env("TODERO_HEARTBEAT_ACTIVE_START", "09:00")
HEARTBEAT_ACTIVE_END: str = _env("TODERO_HEARTBEAT_ACTIVE_END", "22:00")
HEARTBEAT_TARGET_CONVERSATION: str = _env("TODERO_HEARTBEAT_TARGET_CONVERSATION", "")
HEARTBEAT_PROMPT: str = _env("TODERO_HEARTBEAT_PROMPT", "")

# General-purpose tools
WORKSPACE_DIR: Path = Path(_env("TODERO_WORKSPACE_DIR", "")) or DATA_DIR / "workspace"
TAVILY_API_KEY: str = _env("TAVILY_API_KEY")
EXEC_TIMEOUT: int = int(_env("TODERO_EXEC_TIMEOUT", "30"))
WEB_FETCH_MAX_CHARS: int = int(_env("TODERO_WEB_FETCH_MAX_CHARS", "50000"))
WEB_FETCH_TIMEOUT: int = int(_env("TODERO_WEB_FETCH_TIMEOUT", "15"))
WEB_SEARCH_MAX_RESULTS: int = int(_env("TODERO_WEB_SEARCH_MAX_RESULTS", "5"))

# Scheduler
SCHEDULER_POLL_INTERVAL_SECONDS: int = 60


def ensure_data_dirs() -> None:
    """Create data directories if they don't exist."""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    WHATSAPP_AUTH_DIR.mkdir(parents=True, exist_ok=True)
    SOUL_DIR.mkdir(parents=True, exist_ok=True)
    WORKSPACE_DIR.mkdir(parents=True, exist_ok=True)
