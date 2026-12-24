"""LangGraph checkpointer lifecycle (AsyncPostgresSaver on Linux/Render, InMemorySaver fallback on Windows policy blocks)."""

import asyncio
from contextlib import AsyncExitStack
import logging
from urllib.parse import parse_qs, urlencode, urlparse, urlunparse

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver

from app.config import get_settings

logger = logging.getLogger(__name__)


def _psycopg_conn_string(database_url: str) -> str:
    """Normalize DATABASE_URL for psycopg / AsyncConnectionPool."""
    parsed = urlparse(database_url)
    query = parse_qs(parsed.query, keep_blank_values=True)
    # channel_binding can cause handshake errors with some poolers/libpq builds; keep sslmode.
    query.pop("channel_binding", None)
    if "sslmode" not in query and parsed.hostname not in {"localhost", "127.0.0.1", None}:
        query["sslmode"] = ["require"]
    return urlunparse(
        (
            "postgresql",
            parsed.netloc,
            parsed.path,
            parsed.params,
            urlencode(query, doseq=True),
            parsed.fragment,
        )
    )


class CheckpointerManager:
    """Manages a single resilient checkpointer instance across app requests."""

    def __init__(self) -> None:
        self._stack = AsyncExitStack()
        self._saver: BaseCheckpointSaver | None = None

    @property
    def saver(self) -> BaseCheckpointSaver:
        if self._saver is None:
            self._saver = InMemorySaver()
        return self._saver

    async def startup(self) -> BaseCheckpointSaver:
        """Initialize AsyncPostgresSaver with AsyncConnectionPool if available, else InMemorySaver."""
        if self._saver is not None:
            return self._saver

        settings = get_settings()
        if settings.database_url:
            proactor_cls = getattr(asyncio, "ProactorEventLoop", None)
            if proactor_cls is not None and isinstance(
                asyncio.get_running_loop(), proactor_cls
            ):
                logger.warning(
                    "Falling back to InMemorySaver (Windows ProactorEventLoop is unsupported by psycopg async)"
                )
                self._saver = InMemorySaver()
                return self._saver

            try:
                from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
                from psycopg.rows import dict_row
                from psycopg_pool import AsyncConnectionPool

                conninfo = _psycopg_conn_string(settings.database_url)
                pool = AsyncConnectionPool(
                    conninfo=conninfo,
                    min_size=1,
                    max_size=5,
                    timeout=10.0,
                    open=False,
                    check=AsyncConnectionPool.check_connection,
                    kwargs={
                        "autocommit": True,
                        "prepare_threshold": 0,
                        "row_factory": dict_row,
                    },
                )
                await self._stack.enter_async_context(pool)
                await pool.open()
                pg_saver = AsyncPostgresSaver(conn=pool)
                await pg_saver.setup()
                self._saver = pg_saver
                logger.info("Initialized LangGraph AsyncPostgresSaver")
                return self._saver
            except Exception as exc:
                await self._stack.aclose()
                self._stack = AsyncExitStack()
                logger.warning(
                    "Falling back to InMemorySaver (AsyncPostgresSaver unavailable: %s)",
                    exc,
                )

        self._saver = InMemorySaver()
        return self._saver

    async def shutdown(self) -> None:
        """Close pool/resources cleanly on application shutdown."""
        await self._stack.aclose()
        self._stack = AsyncExitStack()
        self._saver = None


_default_manager = CheckpointerManager()


def get_checkpointer_manager() -> CheckpointerManager:
    """Return global CheckpointerManager singleton."""
    return _default_manager
