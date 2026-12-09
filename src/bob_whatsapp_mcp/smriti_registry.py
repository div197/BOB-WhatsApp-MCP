"""Model-neutral registry for optional local memory providers.

This module stores lifecycle metadata and exact chat authorization only. It does
not load a model, index messages, retrieve content, or expose an MCP tool.
"""

from __future__ import annotations

from contextlib import contextmanager
import hashlib
import hmac
import os
from pathlib import Path
import re
import sqlite3
import time
from typing import Any, Iterator


from bob_whatsapp_mcp.paths import ensure_private_dir, ensure_private_file, sqlite_connection


PROTOCOL_VERSION = "bob-smriti-registry/v1"
PROVIDER_ID = re.compile(r"^[a-z][a-z0-9_-]{0,63}$")
ERROR_CODE = re.compile(r"^[a-z0-9][a-z0-9_.-]{0,63}$")
MACHINE_ID = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._:@/+\-]{0,255}$")
STATES = {
    "unavailable", "building", "ready", "needs_reconciliation",
    "degraded", "failed",
}
TRANSITIONS = {
    "unavailable": {"building"},
    "building": {"ready", "failed", "unavailable"},
    "ready": {"building", "needs_reconciliation", "degraded", "unavailable"},
    "needs_reconciliation": {"building", "unavailable"},
    "degraded": {"building", "ready", "failed", "unavailable"},
    "failed": {"building", "unavailable"},
}


def chat_fingerprint(chat_jid: str, scope_key: bytes) -> str:
    if not chat_jid.strip():
        raise ValueError("chat_jid is required")
    return hmac.new(scope_key, chat_jid.encode(), hashlib.sha256).hexdigest()


class SmritiRegistry:
    """Persistent provider metadata with fail-closed lifecycle and chat scope."""

    def __init__(self, database: Path, provider_root: Path, scope_key: bytes):
        if len(scope_key) < 32:
            raise ValueError("scope_key must contain at least 32 bytes")
        self.database = database.resolve()
        self.provider_root = provider_root.resolve()
        self.scope_key = scope_key
        ensure_private_dir(self.database.parent)
        ensure_private_dir(self.provider_root)
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS smriti_providers(
                    provider_id TEXT PRIMARY KEY,
                    kind TEXT NOT NULL,
                    provider_protocol TEXT NOT NULL,
                    model_identity TEXT NOT NULL DEFAULT '',
                    dimensions INTEGER NOT NULL CHECK(dimensions >= 0),
                    index_path TEXT NOT NULL UNIQUE,
                    state TEXT NOT NULL CHECK(state IN (
                      'unavailable','building','ready','needs_reconciliation','degraded','failed'
                    )),
                    generation_id TEXT NOT NULL DEFAULT '',
                    last_cursor INTEGER NOT NULL DEFAULT 0 CHECK(last_cursor >= 0),
                    last_error_code TEXT NOT NULL DEFAULT '',
                    updated_unix INTEGER NOT NULL
                );
                CREATE TABLE IF NOT EXISTS smriti_chat_scopes(
                    provider_id TEXT NOT NULL,
                    chat_fingerprint TEXT NOT NULL,
                    granted_unix INTEGER NOT NULL,
                    PRIMARY KEY(provider_id, chat_fingerprint),
                    FOREIGN KEY(provider_id) REFERENCES smriti_providers(provider_id)
                      ON DELETE CASCADE
                );
                """
            )
        ensure_private_file(self.database)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with sqlite_connection(
            self.database,
            timeout=5,
            row_factory=sqlite3.Row,
            pragmas=("PRAGMA foreign_keys = ON", "PRAGMA busy_timeout = 5000", "PRAGMA journal_mode = WAL"),
        ) as connection:
            yield connection

    def _safe_index_path(self, value: Path) -> Path:
        resolved = value.resolve()
        if not resolved.is_relative_to(self.provider_root):
            raise ValueError("provider index must remain beneath the private provider root")
        return resolved

    def register(
        self,
        provider_id: str,
        *,
        kind: str,
        provider_protocol: str,
        index_path: Path,
        model_identity: str = "",
        dimensions: int = 0,
    ) -> None:
        if not PROVIDER_ID.fullmatch(provider_id):
            raise ValueError("invalid provider_id")
        identifiers = (kind, provider_protocol, model_identity) if model_identity else (kind, provider_protocol)
        if any(not MACHINE_ID.fullmatch(value) for value in identifiers):
            raise ValueError("provider identifiers must be bounded machine-safe values")
        if dimensions < 0:
            raise ValueError("dimensions must be nonnegative")
        safe_path = self._safe_index_path(index_path)
        with self._connect() as connection:
            connection.execute(
                """
                INSERT INTO smriti_providers(
                  provider_id,kind,provider_protocol,model_identity,dimensions,
                  index_path,state,updated_unix
                ) VALUES (?,?,?,?,?,?,'unavailable',?)
                """,
                (provider_id, kind, provider_protocol, model_identity, dimensions,
                 str(safe_path), int(time.time())),
            )

    def transition(
        self,
        provider_id: str,
        target: str,
        *,
        generation_id: str = "",
        last_cursor: int | None = None,
        error_code: str = "",
    ) -> None:
        if target not in STATES:
            raise ValueError("invalid provider state")
        if error_code and not ERROR_CODE.fullmatch(error_code):
            raise ValueError("error_code must be a bounded machine code, not free text")
        if last_cursor is not None and last_cursor < 0:
            raise ValueError("last_cursor must be nonnegative")
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT state,last_cursor,generation_id FROM smriti_providers WHERE provider_id=?",
                (provider_id,),
            ).fetchone()
            if row is None:
                raise KeyError(provider_id)
            current = str(row["state"])
            if target == current or target not in TRANSITIONS[current]:
                raise ValueError(f"invalid provider transition: {current} -> {target}")
            cursor = int(row["last_cursor"]) if last_cursor is None else last_cursor
            generation = generation_id or str(row["generation_id"])
            connection.execute(
                """
                UPDATE smriti_providers SET state=?,generation_id=?,last_cursor=?,
                  last_error_code=?,updated_unix=? WHERE provider_id=?
                """,
                (target, generation, cursor, error_code, int(time.time()), provider_id),
            )
            connection.commit()

    def grant_chat(self, provider_id: str, chat_jid: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO smriti_chat_scopes VALUES (?,?,?)",
                (provider_id, chat_fingerprint(chat_jid, self.scope_key), int(time.time())),
            )

    def revoke_chat(self, provider_id: str, chat_jid: str) -> None:
        with self._connect() as connection:
            connection.execute(
                "DELETE FROM smriti_chat_scopes WHERE provider_id=? AND chat_fingerprint=?",
                (provider_id, chat_fingerprint(chat_jid, self.scope_key)),
            )

    def is_chat_authorized(self, provider_id: str, chat_jid: str) -> bool:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT 1 FROM smriti_chat_scopes s JOIN smriti_providers p USING(provider_id)
                WHERE s.provider_id=? AND s.chat_fingerprint=? AND p.state='ready'
                """,
                (provider_id, chat_fingerprint(chat_jid, self.scope_key)),
            ).fetchone()
        return row is not None

    def status(self, provider_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                """
                SELECT provider_id,kind,provider_protocol,model_identity,dimensions,state,
                  generation_id,last_cursor,last_error_code,updated_unix
                FROM smriti_providers WHERE provider_id=?
                """,
                (provider_id,),
            ).fetchone()
            if row is None:
                return {"protocol": PROTOCOL_VERSION, "available": False,
                        "state": "unavailable", "error_code": "provider.not_registered"}
            result = dict(row)
            result.update({"protocol": PROTOCOL_VERSION,
                           "available": row["state"] in {"ready", "degraded"}})
            return result
