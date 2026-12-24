"""Application configuration and database URL helpers."""

from functools import lru_cache
import os
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Typed environment settings loaded from environment variables or .env."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    database_url: str = ""
    google_api_key: str = ""
    model: str = "google_genai:gemini-3.5-flash-lite"
    groq_api_key: str = ""
    fallback_model: str = "groq:llama-3.3-70b-versatile"
    public_url: str = "http://localhost:8000"
    sim_speed: float = 1.0
    enforce_open_hours: bool = False
    dev_mcp_token: str = ""
    eval_token_rate_limit_per_min: int = 60

    @property
    def async_database_url(self) -> str:
        """Convert a Postgres URI to an asyncpg-compatible SQLAlchemy URI."""
        if not self.database_url:
            return ""
        parsed = urlparse(self.database_url)
        scheme = "postgresql+asyncpg"
        query = parse_qs(parsed.query, keep_blank_values=True)
        sslmode = query.pop("sslmode", [None])[0]
        query.pop("channel_binding", None)
        if sslmode in {"require", "verify-ca", "verify-full"} or (
            "ssl" not in query and parsed.hostname not in {"localhost", "127.0.0.1", None}
        ):
            query["ssl"] = ["require"]
        return urlunparse(
            (
                scheme,
                parsed.netloc,
                parsed.path,
                parsed.params,
                urlencode(query, doseq=True),
                parsed.fragment,
            )
        )

    @property
    def allowed_hosts(self) -> list[str]:
        """Host headers permitted by MCP DNS-rebinding protection."""
        hosts = {
            "localhost",
            "localhost:*",
            "127.0.0.1",
            "127.0.0.1:*",
            "testserver",
            "testserver:*",
        }
        parsed = urlparse(self.public_url)
        if parsed.netloc:
            hosts.add(parsed.netloc)
        if parsed.hostname:
            hosts.add(parsed.hostname)
            hosts.add(f"{parsed.hostname}:*")
        render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
        if render_host:
            hosts.add(render_host)
            hosts.add(f"{render_host}:*")
        return sorted(hosts)

    @property
    def allowed_origins(self) -> list[str]:
        """Origin headers permitted for browser-based MCP clients."""
        origins = {
            "http://localhost:*",
            "https://localhost:*",
            "http://127.0.0.1:*",
            "https://127.0.0.1:*",
            "http://testserver",
            "http://testserver:*",
        }
        parsed = urlparse(self.public_url)
        if parsed.scheme and parsed.netloc:
            origins.add(f"{parsed.scheme}://{parsed.netloc}")
        render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
        if render_host:
            origins.add(f"https://{render_host}")
        return sorted(origins)

    @property
    def public_base_url(self) -> str:
        """Canonical public base URL without trailing slash."""
        render_host = os.environ.get("RENDER_EXTERNAL_HOSTNAME", "").strip()
        if self.public_url == "http://localhost:8000" and render_host:
            return f"https://{render_host}"
        return self.public_url.rstrip("/")


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings instance."""
    return Settings()
