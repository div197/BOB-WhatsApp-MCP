"""Zero-dependency local hybrid BM25 + character-trigram memory engine wired to SmritiGateway."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
from typing import Any, Callable, Iterator, Sequence

from bob_whatsapp_mcp.paths import (
    connect_sqlite,
    create_private_secret_file,
    ensure_private_dir,
    ensure_private_file,
    sqlite_connection,
    sqlite_ro_uri,
)
from bob_whatsapp_mcp.smriti_contract import CONTRACT_VERSION, Candidate, ProviderDescriptor, SmritiGateway
from bob_whatsapp_mcp.smriti_registry import SmritiRegistry
from bob_whatsapp_mcp.whatsapp import _sqlite_julian_expr


DEFAULT_PROVIDER_ID = "local-hybrid"
DEFAULT_PROTOCOL = "bob-bm25-trigram/v1"
DEFAULT_MODEL_IDENTITY = "bm25-trigram-lexical-v1"
_TOKEN_RE = re.compile(r"[\w]{2,}", re.UNICODE)

EmbedderFn = Callable[[Sequence[str]], Sequence[Sequence[float]]]


def _tokenize(text: str) -> list[str]:
    lowered = text.lower().strip()
    words = _TOKEN_RE.findall(lowered)
    tokens: list[str] = list(words)
    for word in words:
        if len(word) >= 4:
            for idx in range(len(word) - 2):
                tokens.append(f"3g:{word[idx:idx + 3]}")
    return tokens


def _content_sha256(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    if not a or len(a) != len(b):
        return 0.0
    dot = sum(x * y for x, y in zip(a, b))
    norm_a = math.sqrt(sum(x * x for x in a))
    norm_b = math.sqrt(sum(y * y for y in b))
    if norm_a == 0.0 or norm_b == 0.0:
        return 0.0
    return dot / (norm_a * norm_b)


def load_or_create_scope_key(state_dir: Path) -> bytes:
    """Return the persistent 32-byte HMAC scope key for Smriti chat scope isolation."""
    key_path = state_dir / "smriti" / "scope.key"
    if not key_path.is_file():
        import secrets

        value = secrets.token_hex(32) + "\n"
        try:
            create_private_secret_file(key_path, value)
        except FileExistsError:
            pass
    raw = bytes.fromhex(key_path.read_text(encoding="utf-8").strip())
    if len(raw) < 32:
        raise RuntimeError("smriti scope key is invalid")
    return raw


class LocalHybridAdapter:
    """Persistent SQLite BM25 + optional vector hybrid adapter verified via SmritiGateway."""

    def __init__(
        self,
        index_path: Path,
        *,
        provider_id: str = DEFAULT_PROVIDER_ID,
        model_identity: str = DEFAULT_MODEL_IDENTITY,
        dimensions: int = 0,
        embed_fn: EmbedderFn | None = None,
    ) -> None:
        self.index_path = index_path.resolve()
        self.embed_fn = embed_fn
        self.descriptor = ProviderDescriptor(
            provider_id=provider_id,
            provider_protocol=DEFAULT_PROTOCOL,
            model_identity=model_identity,
            dimensions=dimensions,
        )
        ensure_private_dir(self.index_path.parent)
        self._init_schema()
        ensure_private_file(self.index_path)

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with sqlite_connection(
            self.index_path,
            timeout=5,
            row_factory=sqlite3.Row,
            pragmas=("PRAGMA busy_timeout = 5000", "PRAGMA journal_mode = WAL", "PRAGMA foreign_keys = ON"),
        ) as conn:
            yield conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS smriti_docs (
                    chat_jid TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    content_sha256 TEXT NOT NULL,
                    doc_len INTEGER NOT NULL,
                    vector_json TEXT NOT NULL DEFAULT '[]',
                    timestamp TEXT NOT NULL DEFAULT '',
                    PRIMARY KEY (chat_jid, message_id)
                );
                CREATE TABLE IF NOT EXISTS smriti_postings (
                    chat_jid TEXT NOT NULL,
                    term TEXT NOT NULL,
                    message_id TEXT NOT NULL,
                    tf INTEGER NOT NULL,
                    PRIMARY KEY (chat_jid, term, message_id),
                    FOREIGN KEY (chat_jid, message_id) REFERENCES smriti_docs(chat_jid, message_id)
                      ON DELETE CASCADE
                );
                CREATE INDEX IF NOT EXISTS idx_smriti_postings_term ON smriti_postings(chat_jid, term);
                """
            )

    def index_rows(self, chat_jid: str, rows: Sequence[tuple[str, str, str]]) -> dict[str, int]:
        """Index `(message_id, content, timestamp)` tuples for one chat idempotently."""
        cleaned: list[tuple[str, str, str, list[str], str]] = []
        active_ids: set[str] = set()
        texts_to_embed: list[str] = []

        for message_id, content, timestamp in rows:
            if not content or not content.strip():
                continue
            tokens = _tokenize(content)
            if not tokens:
                continue
            digest = _content_sha256(content)
            active_ids.add(message_id)
            cleaned.append((message_id, digest, timestamp or "", tokens, content))
            texts_to_embed.append(content)

        vectors: list[list[float]] = []
        if self.embed_fn is not None and texts_to_embed:
            raw_vectors = self.embed_fn(texts_to_embed)
            vectors = [[float(x) for x in vec] for vec in raw_vectors]

        indexed = 0
        removed = 0
        with self._connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            existing_ids = {
                row[0]
                for row in conn.execute(
                    "SELECT message_id FROM smriti_docs WHERE chat_jid = ?",
                    (chat_jid,),
                )
            }
            for stale_id in existing_ids - active_ids:
                conn.execute(
                    "DELETE FROM smriti_docs WHERE chat_jid = ? AND message_id = ?",
                    (chat_jid, stale_id),
                )
                removed += 1

            for idx, (message_id, digest, timestamp, tokens, _raw_text) in enumerate(cleaned):
                prior = conn.execute(
                    "SELECT content_sha256 FROM smriti_docs WHERE chat_jid = ? AND message_id = ?",
                    (chat_jid, message_id),
                ).fetchone()
                if prior is not None and prior["content_sha256"] == digest:
                    continue
                vec_json = json.dumps(vectors[idx]) if idx < len(vectors) else "[]"
                conn.execute("DELETE FROM smriti_postings WHERE chat_jid = ? AND message_id = ?", (chat_jid, message_id))
                conn.execute(
                    """
                    INSERT INTO smriti_docs(chat_jid, message_id, content_sha256, doc_len, vector_json, timestamp)
                    VALUES (?, ?, ?, ?, ?, ?)
                    ON CONFLICT(chat_jid, message_id) DO UPDATE SET
                      content_sha256 = excluded.content_sha256,
                      doc_len = excluded.doc_len,
                      vector_json = excluded.vector_json,
                      timestamp = excluded.timestamp
                    """,
                    (chat_jid, message_id, digest, len(tokens), vec_json, timestamp),
                )
                counts = Counter(tokens)
                conn.executemany(
                    "INSERT INTO smriti_postings(chat_jid, term, message_id, tf) VALUES (?, ?, ?, ?)",
                    [(chat_jid, term, message_id, tf) for term, tf in counts.items()],
                )
                indexed += 1
            conn.commit()
        return {"indexed": indexed, "removed": removed, "total": len(active_ids)}

    def search(self, *, query: str, chat_jid: str, limit: int) -> Sequence[Candidate]:
        query_tokens = _tokenize(query)
        with self._connect() as conn:
            stats = conn.execute(
                "SELECT COUNT(*) AS doc_count, COALESCE(AVG(doc_len), 0.0) AS avg_len FROM smriti_docs WHERE chat_jid = ?",
                (chat_jid,),
            ).fetchone()
            doc_count = int(stats["doc_count"]) if stats else 0
            avg_len = float(stats["avg_len"]) if stats and stats["avg_len"] else 1.0
            if doc_count == 0:
                return []

            bm25_scores: dict[str, float] = {}
            doc_meta: dict[str, tuple[str, int, str]] = {}
            k1 = 1.5
            b = 0.75

            if query_tokens:
                unique_terms = list(dict.fromkeys(query_tokens))
                placeholders = ",".join("?" for _ in unique_terms)
                rows = conn.execute(
                    f"""
                    SELECT p.term, p.message_id, p.tf, d.doc_len, d.content_sha256, d.vector_json
                    FROM smriti_postings p
                    JOIN smriti_docs d ON d.chat_jid = p.chat_jid AND d.message_id = p.message_id
                    WHERE p.chat_jid = ? AND p.term IN ({placeholders})
                    """,
                    (chat_jid, *unique_terms),
                ).fetchall()

                df_by_term: dict[str, int] = Counter()
                for row in rows:
                    df_by_term[row["term"]] += 1

                for row in rows:
                    msg_id = row["message_id"]
                    doc_meta[msg_id] = (row["content_sha256"], int(row["doc_len"]), row["vector_json"])
                    df = df_by_term[row["term"]]
                    idf = math.log(1.0 + (doc_count - df + 0.5) / (df + 0.5))
                    tf = float(row["tf"])
                    dl = float(row["doc_len"])
                    term_score = idf * (tf * (k1 + 1.0)) / (tf + k1 * (1.0 - b + b * (dl / max(avg_len, 1.0))))
                    bm25_scores[msg_id] = bm25_scores.get(msg_id, 0.0) + term_score

            query_vec: list[float] | None = None
            if self.embed_fn is not None and self.descriptor.dimensions > 0:
                raw_q = self.embed_fn([query])
                if raw_q:
                    query_vec = [float(x) for x in raw_q[0]]
                    for row in conn.execute(
                        "SELECT message_id, content_sha256, doc_len, vector_json FROM smriti_docs WHERE chat_jid = ?",
                        (chat_jid,),
                    ):
                        msg_id = row["message_id"]
                        doc_meta.setdefault(msg_id, (row["content_sha256"], int(row["doc_len"]), row["vector_json"]))

            if not doc_meta:
                return []

            max_bm25 = max(bm25_scores.values(), default=0.0)
            scored: list[Candidate] = []
            for msg_id, (digest, _dl, vec_json) in doc_meta.items():
                lex = (bm25_scores.get(msg_id, 0.0) / max_bm25) if max_bm25 > 0.0 else 0.0
                if query_vec is not None and vec_json != "[]":
                    doc_vec = json.loads(vec_json)
                    sem = max(0.0, _cosine(query_vec, doc_vec))
                    final = 0.6 * lex + 0.4 * sem
                else:
                    final = lex
                if final <= 0.0:
                    continue
                scored.append(
                    Candidate(
                        message_id=msg_id,
                        score=min(1.0, round(final, 6)),
                        content_sha256=digest,
                    )
                )

        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:limit]


class LocalHybridSmritiEngine:
    """High-level coordinator uniting SmritiRegistry, LocalHybridAdapter, and SmritiGateway."""

    def __init__(
        self,
        state_dir: Path,
        messages_db: str | Path,
        *,
        embed_fn: EmbedderFn | None = None,
        dimensions: int = 0,
        model_identity: str = DEFAULT_MODEL_IDENTITY,
    ) -> None:
        self.state_dir = state_dir.resolve()
        self.messages_db = Path(messages_db).expanduser()
        smriti_root = ensure_private_dir(self.state_dir / "smriti")
        providers_root = ensure_private_dir(smriti_root / "providers")
        scope_key = load_or_create_scope_key(self.state_dir)
        self.registry = SmritiRegistry(smriti_root / "registry.db", providers_root, scope_key)
        self.index_path = providers_root / DEFAULT_PROVIDER_ID / "index.sqlite"
        self.adapter = LocalHybridAdapter(
            self.index_path,
            model_identity=model_identity,
            dimensions=dimensions,
            embed_fn=embed_fn,
        )

    def _ensure_registered(self) -> None:
        status = self.registry.status(DEFAULT_PROVIDER_ID)
        if status.get("error_code") == "provider.not_registered":
            self.registry.register(
                DEFAULT_PROVIDER_ID,
                kind="hybrid_bm25" if self.adapter.descriptor.dimensions == 0 else "hybrid_bm25_vector",
                provider_protocol=self.adapter.descriptor.provider_protocol,
                index_path=self.index_path,
                model_identity=self.adapter.descriptor.model_identity,
                dimensions=self.adapter.descriptor.dimensions,
            )

    def _read_current_message(self, message_id: str, chat_jid: str) -> dict[str, Any] | None:
        with sqlite_connection(sqlite_ro_uri(self.messages_db), uri=True, timeout=5, row_factory=sqlite3.Row) as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
            deleted_expr = "deleted_at" if "deleted_at" in cols else "NULL AS deleted_at"
            row = conn.execute(
                f"SELECT id, chat_jid, content, timestamp, is_from_me, {deleted_expr} FROM messages WHERE id = ? AND chat_jid = ?",
                (message_id, chat_jid),
            ).fetchone()
            return dict(row) if row is not None else None

    def index_chat(self, chat_jid: str, *, limit: int = 5000) -> dict[str, Any]:
        """Authorize a chat scope in SmritiRegistry and build/refresh its hybrid search index."""
        if not chat_jid.strip():
            raise ValueError("chat_jid is required")
        limit = max(1, min(limit, 50_000))
        self._ensure_registered()
        if not self.registry.is_chat_authorized(DEFAULT_PROVIDER_ID, chat_jid):
            try:
                self.registry.grant_chat(DEFAULT_PROVIDER_ID, chat_jid)
            except sqlite3.IntegrityError:
                pass

        self.registry.transition(DEFAULT_PROVIDER_ID, "building", generation_id="gen-1")
        try:
            with sqlite_connection(sqlite_ro_uri(self.messages_db), uri=True, timeout=5, row_factory=sqlite3.Row) as conn:
                cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
                deleted_filter = "AND deleted_at IS NULL" if "deleted_at" in cols else ""
                rows = conn.execute(
                    f"""
                    SELECT id, content, timestamp FROM messages
                    WHERE chat_jid = ? {deleted_filter} AND content IS NOT NULL AND content <> ''
                    ORDER BY {_sqlite_julian_expr('timestamp')} DESC, rowid DESC
                    LIMIT ?
                    """,
                    (chat_jid, limit),
                ).fetchall()
            counts = self.adapter.index_rows(
                chat_jid,
                [(str(r["id"]), str(r["content"]), str(r["timestamp"] or "")) for r in rows],
            )
            with sqlite_connection(sqlite_ro_uri(self.messages_db), uri=True, timeout=5) as conn:
                max_rowid_row = conn.execute("SELECT COALESCE(MAX(rowid), 0) FROM messages").fetchone()
                last_cursor = int(max_rowid_row[0]) if max_rowid_row else 0
            self.registry.transition(
                DEFAULT_PROVIDER_ID,
                "ready",
                generation_id=f"gen-{last_cursor}",
                last_cursor=last_cursor,
            )
            return {
                "success": True,
                "provider_id": DEFAULT_PROVIDER_ID,
                "chat_jid": chat_jid,
                **counts,
                "last_cursor": last_cursor,
            }
        except Exception as exc:
            self.registry.transition(DEFAULT_PROVIDER_ID, "failed", error_code="index.build_failed")
            raise RuntimeError(f"Failed to index chat memory: {exc}") from exc

    def index_recent_chats(
        self,
        *,
        limit_chats: int = 20,
        messages_per_chat: int = 2000,
        include_groups: bool = True,
    ) -> dict[str, Any]:
        """Authorize top active chats in SmritiRegistry and warm their local hybrid indexes."""
        limit_chats = max(1, min(limit_chats, 100))
        messages_per_chat = max(1, min(messages_per_chat, 20_000))
        if not self.messages_db.is_file():
            raise RuntimeError(f"Messages database not found: {self.messages_db}")
        group_clause = "" if include_groups else "AND jid NOT LIKE '%@g.us'"
        with connect_sqlite(sqlite_ro_uri(self.messages_db), uri=True, timeout=5) as conn:
            chat_rows = conn.execute(
                f"""
                SELECT jid FROM chats
                WHERE jid <> 'status@broadcast'
                  AND jid NOT LIKE '%@newsletter'
                  AND jid NOT LIKE '%@broadcast'
                  {group_clause}
                ORDER BY {_sqlite_julian_expr('last_message_time')} DESC, jid ASC
                LIMIT ?
                """,
                (limit_chats,),
            ).fetchall()
        summaries: list[dict[str, Any]] = []
        total_indexed = 0
        total_removed = 0
        total_docs = 0
        for row in chat_rows:
            cjid = str(row[0] or "").strip()
            if not cjid:
                continue
            res = self.index_chat(cjid, limit=messages_per_chat)
            total_indexed += int(res.get("indexed", 0))
            total_removed += int(res.get("removed", 0))
            total_docs += int(res.get("total", 0))
            summaries.append({"chat_jid": cjid, "indexed": res.get("indexed", 0), "total": res.get("total", 0)})
        return {
            "success": True,
            "provider_id": DEFAULT_PROVIDER_ID,
            "indexed_chats": len(summaries),
            "indexed": total_indexed,
            "removed": total_removed,
            "total": total_docs,
            "chats": summaries,
        }

    def search_chat(self, *, chat_jid: str, query: str, limit: int = 10) -> dict[str, Any]:
        """Run chat-scoped hybrid retrieval verified against live source state via SmritiGateway."""
        self._ensure_registered()
        gateway = SmritiGateway(
            self.registry,
            {DEFAULT_PROVIDER_ID: self.adapter},
            self._read_current_message,
        )
        return gateway.retrieve(
            provider_id=DEFAULT_PROVIDER_ID,
            chat_jid=chat_jid,
            query=query,
            limit=limit,
        )

    def search_authorized_memory(
        self,
        *,
        query: str,
        limit: int = 10,
        max_chats: int = 100,
    ) -> dict[str, Any]:
        """Query all owner-authorized indexed chats via SmritiGateway without bypassing per-chat scope."""
        cleaned = (query or "").strip()
        if not cleaned:
            raise ValueError("query is required")
        limit = max(1, min(limit, 50))
        max_chats = max(1, min(max_chats, 200))
        self._ensure_registered()
        with self.adapter._connect() as idx_conn:
            indexed_chats = [
                str(r[0])
                for r in idx_conn.execute("SELECT DISTINCT chat_jid FROM smriti_docs LIMIT ?", (max_chats,))
                if r and r[0]
            ]
        authorized_chats = [
            cjid for cjid in indexed_chats if self.registry.is_chat_authorized(DEFAULT_PROVIDER_ID, cjid)
        ]
        if not authorized_chats:
            return {
                "success": True,
                "available": False,
                "state": "unavailable",
                "error_code": "scope.not_authorized",
                "provider_id": DEFAULT_PROVIDER_ID,
                "contract": CONTRACT_VERSION,
                "authorized_chats": 0,
                "untrusted_content": True,
                "results": [],
            }

        chat_names: dict[str, str] = {}
        if self.messages_db.is_file():
            with connect_sqlite(sqlite_ro_uri(self.messages_db), uri=True, timeout=5) as msg_conn:
                for row in msg_conn.execute("SELECT jid, COALESCE(name, '') FROM chats"):
                    if row and row[0] and row[1]:
                        chat_names[str(row[0])] = str(row[1])

        gateway = SmritiGateway(
            self.registry,
            {DEFAULT_PROVIDER_ID: self.adapter},
            self._read_current_message,
        )
        merged: list[dict[str, Any]] = []
        dropped = {"invalid": 0, "duplicate": 0, "missing": 0, "revoked": 0, "stale": 0}
        provider_meta: dict[str, Any] = {}
        for cjid in authorized_chats:
            sub = gateway.retrieve(
                provider_id=DEFAULT_PROVIDER_ID,
                chat_jid=cjid,
                query=cleaned,
                limit=limit,
            )
            if not sub.get("available"):
                continue
            if not provider_meta and isinstance(sub.get("provider"), dict):
                provider_meta = sub["provider"]
            for k in dropped:
                dropped[k] += int((sub.get("dropped_candidates") or {}).get(k, 0))
            for item in sub.get("results") or ():
                enriched = dict(item)
                enriched["chat_jid"] = cjid
                enriched["chat_name"] = chat_names.get(cjid, "")
                merged.append(enriched)

        merged.sort(key=lambda item: (float(item.get("score", 0.0)), str(item.get("timestamp") or "")), reverse=True)
        return {
            "success": True,
            "available": True,
            "state": "ready",
            "contract": CONTRACT_VERSION,
            "provider": provider_meta,
            "chat_scope_authorized": True,
            "authorized_chats": len(authorized_chats),
            "current_state_recheck_required_before_action": True,
            "untrusted_content": True,
            "dropped_candidates": dropped,
            "results": merged[:limit],
        }
