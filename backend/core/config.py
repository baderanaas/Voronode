from typing import Literal, Optional
from urllib.parse import urlsplit

from pydantic import field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

_PLACEHOLDER_SECRETS = {
    "change-me-in-production",
    "change-me-use-a-long-random-string",
    "change-me",
    "secret",
    "changeme",
}
_WEAK_DB_PASSWORDS = {"voronode123", "neo4j", "password", "postgres", "change-me"}
MIN_JWT_SECRET_CHARS = 32
MIN_JWT_SECRET_DISTINCT_CHARS = 10
MIN_PRODUCTION_DB_PASSWORD_CHARS = 12


def _is_weak_db_password(password: str) -> bool:
    """Too short for production, or a value published in this repo or common defaults."""
    return (
        len(password) < MIN_PRODUCTION_DB_PASSWORD_CHARS
        or password.lower() in _WEAK_DB_PASSWORDS
        or "change-me" in password.lower()
    )


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env", case_sensitive=False, hide_input_in_errors=True
    )

    # LLM
    groq_api_key: str
    groq_model: str = "openai/gpt-oss-120b"
    groq_extraction_temperature: float = 0.1
    groq_validation_temperature: float = 0.3
    groq_max_retries: int = 3

    # Embeddings
    openai_api_key: str
    openai_embedding_model: str = "text-embedding-3-small"

    # Multi-Agent Chat
    openai_chat_model: str = "gpt-4o-mini"  # For conversational agents

    # Gemini (for Planner agent)
    gemini_api_key: str
    gemini_model: str = "gemini-2.5-pro"  # For planner agent

    # Anthropic (for Cypher query tool)
    anthropic_api_key: Optional[str] = None
    anthropic_model: str = "claude-haiku-4-5-20251001"  # For Cypher query generation

    # Web Search
    tavily_api_key: Optional[str] = None  # Optional for WebSearchTool

    # Neo4j
    neo4j_uri: str = "bolt://localhost:7687"
    neo4j_user: str = "neo4j"
    neo4j_password: str

    # ChromaDB
    chromadb_host: str = "localhost"
    chromadb_port: int = 8000

    # Invoice Processing
    invoice_extraction_timeout: int = 30
    enable_semantic_validation: bool = True

    # API
    api_upload_max_size: int = 10 * 1024 * 1024  # 10MB

    # Workflow configuration
    workflow_max_retries: int = 3
    workflow_quarantine_high_risk: bool = True

    # Compliance Auditor
    enable_compliance_audit: bool = True
    compliance_price_tolerance_percent: float = 0.05
    compliance_retention_tolerance_percent: float = 0.01
    compliance_quarantine_on_violation: bool = True
    compliance_critical_threshold: int = 1
    compliance_high_threshold: int = 2

    # Database (Postgres — replaces all SQLite databases)
    database_url: str = "postgresql://postgres:postgres@localhost:5432/voronode"

    # Memory / conversation persistence
    conversation_window_size: int = 10   # recent messages sent to planner
    memory_search_limit: int = 5         # Mem0 memories injected per request
    memory_max_chars: int = 1500         # cap on total memory text

    # JWT Authentication
    jwt_secret_key: str
    jwt_algorithm: Literal["HS256", "HS384", "HS512"] = "HS256"
    jwt_expiry_minutes: int = 60 * 24  # 24 hours

    # General
    log_level: str = "INFO"
    env: str = "development"

    @field_validator("jwt_secret_key")
    @classmethod
    def _jwt_secret_is_strong(cls, value: str) -> str:
        """Tokens signed with a short or published key can be forged by anyone."""
        if value.strip().lower() in _PLACEHOLDER_SECRETS or "change-me" in value.lower():
            raise ValueError("JWT_SECRET_KEY is a placeholder; generate a random one")
        if len(value) < MIN_JWT_SECRET_CHARS:
            raise ValueError(f"JWT_SECRET_KEY must be at least {MIN_JWT_SECRET_CHARS} characters")
        if len(set(value)) < MIN_JWT_SECRET_DISTINCT_CHARS:
            raise ValueError("JWT_SECRET_KEY is too repetitive; generate a random one")
        return value

    @field_validator("neo4j_password")
    @classmethod
    def _neo4j_password_set(cls, value: str) -> str:
        """An empty value would only fail later, at the first Neo4j query."""
        if not value.strip():
            raise ValueError("NEO4J_PASSWORD must not be empty")
        return value

    @model_validator(mode="after")
    def _no_weak_credentials_in_production(self) -> "Settings":
        """Development may use the local docker passwords; production may not."""
        if self.env.lower() not in {"production", "prod"}:
            return self
        if _is_weak_db_password(self.neo4j_password):
            raise ValueError(
                f"NEO4J_PASSWORD must be at least {MIN_PRODUCTION_DB_PASSWORD_CHARS} "
                "characters and not a known default"
            )
        if _is_weak_db_password(urlsplit(self.database_url).password or ""):
            raise ValueError(
                f"DATABASE_URL password must be at least {MIN_PRODUCTION_DB_PASSWORD_CHARS} "
                "characters and not a known default"
            )
        return self


settings = Settings()
