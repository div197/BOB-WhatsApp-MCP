import atexit
import base64
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
from html.parser import HTMLParser
import io
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import struct
import subprocess
import sys
import tempfile
import threading
from typing import Any, Dict, List, Optional, Tuple
import xml.etree.ElementTree as ET
import zipfile
import zlib

import requests
from requests.adapters import HTTPAdapter

from bob_whatsapp_mcp import audio
from bob_whatsapp_mcp.paths import connect_sqlite, default_state_dir, resolve_system_binary, sqlite_ro_uri
from bob_whatsapp_mcp.secrets_store import detect_secret_backend, load_native_secret

_DEFAULT_STATE_DIR = default_state_dir()
DEFAULT_MESSAGES_DB_PATH = str(_DEFAULT_STATE_DIR / "bridge" / "store" / "messages.db")
MESSAGE_SCHEMA_VERSION = 2
MESSAGE_SEMANTIC_COLUMNS = {
    "message_kind", "structured_data", "quoted_message_id", "quoted_sender_jid",
    "is_forwarded", "forwarding_score",
}
_INITIAL_MESSAGES_DB_PATH = (
    os.environ.get("BOB_WHATSAPP_MESSAGES_DB", "").strip()
    or os.environ.get("WHATSAPP_MESSAGES_DB", "").strip()
    or DEFAULT_MESSAGES_DB_PATH
)
MESSAGES_DB_PATH = _INITIAL_MESSAGES_DB_PATH
WHATSAPP_API_BASE_URL = (
    os.environ.get("BOB_WHATSAPP_API_BASE_URL", "").strip()
    or os.environ.get("WHATSAPP_API_BASE_URL", "").strip()
    or f"http://127.0.0.1:{os.environ.get('BOB_WHATSAPP_PORT', '8080').strip() or '8080'}/api"
).rstrip("/")
WHATSAPP_BRIDGE_UDS = os.environ.get("BOB_WHATSAPP_BRIDGE_UDS", "").strip()
WHATSAPP_READ_VIA_BRIDGE = os.environ.get("BOB_WHATSAPP_READ_VIA_BRIDGE", "0") == "1"
_DEFAULT_BRIDGE_TOKEN_FILE = str(_DEFAULT_STATE_DIR / "bridge.token")
BRIDGE_TOKEN_FILE = (
    os.environ.get("BOB_WHATSAPP_BRIDGE_TOKEN_FILE", "").strip()
    or os.environ.get("WHATSAPP_BRIDGE_TOKEN_FILE", "").strip()
    or _DEFAULT_BRIDGE_TOKEN_FILE
)


def _active_uds_socket() -> str:
    return (os.environ.get("BOB_WHATSAPP_BRIDGE_UDS") or WHATSAPP_BRIDGE_UDS).strip()


def _should_read_via_bridge() -> bool:
    return bool(
        _active_uds_socket()
        or os.environ.get("BOB_WHATSAPP_READ_VIA_BRIDGE", "") == "1"
        or WHATSAPP_READ_VIA_BRIDGE
    )


_ORIGINAL_REQUESTS_GET = requests.get
_ORIGINAL_REQUESTS_POST = requests.post
_HTTP_CLIENT_LOCK = threading.Lock()
_UDS_CLIENTS: Dict[str, Any] = {}
_TCP_SESSION: Optional[requests.Session] = None


def reset_bridge_http_clients() -> None:
    """Close and clear pooled loopback TCP and Unix socket HTTP clients."""
    global _TCP_SESSION
    with _HTTP_CLIENT_LOCK:
        for client in _UDS_CLIENTS.values():
            try:
                client.close()
            except Exception:
                pass
        _UDS_CLIENTS.clear()
        if _TCP_SESSION is not None:
            try:
                _TCP_SESSION.close()
            except Exception:
                pass
            _TCP_SESSION = None


atexit.register(reset_bridge_http_clients)


def _get_uds_client(uds_path: str) -> Any:
    import httpx

    with _HTTP_CLIENT_LOCK:
        client = _UDS_CLIENTS.get(uds_path)
        if client is None or getattr(client, "is_closed", False):
            client = httpx.Client(
                transport=httpx.HTTPTransport(uds=uds_path),
                base_url="http://bob-bridge.local",
                trust_env=False,
            )
            _UDS_CLIENTS[uds_path] = client
        return client


def _drop_uds_client(uds_path: str) -> None:
    with _HTTP_CLIENT_LOCK:
        client = _UDS_CLIENTS.pop(uds_path, None)
        if client is not None:
            try:
                client.close()
            except Exception:
                pass


def _get_tcp_session() -> requests.Session:
    global _TCP_SESSION
    with _HTTP_CLIENT_LOCK:
        if _TCP_SESSION is None:
            session = requests.Session()
            adapter = HTTPAdapter(pool_connections=16, pool_maxsize=32)
            session.mount("http://", adapter)
            session.mount("https://", adapter)
            _TCP_SESSION = session
        return _TCP_SESSION


def _normalize_bridge_path(url_or_path: str) -> str:
    if url_or_path.startswith(("http://", "https://")):
        from urllib.parse import urlparse

        return urlparse(url_or_path).path or "/"
    return f"/api/{url_or_path.lstrip('/')}"


def _refresh_runtime_from_state_dir() -> bool:
    """Reload updated loopback URL or UDS path from bridge.runtime.json after a service restart."""
    global WHATSAPP_API_BASE_URL, WHATSAPP_BRIDGE_UDS, WHATSAPP_READ_VIA_BRIDGE, MESSAGES_DB_PATH
    state_dir = Path(
        os.environ.get("BOB_WHATSAPP_HOME", "").strip()
        or os.environ.get("BOB_WHATSAPP_STATE_DIR", "").strip()
        or str(_DEFAULT_STATE_DIR)
    ).expanduser()
    runtime_file = state_dir / "bridge.runtime.json"
    if not runtime_file.is_file():
        return False
    try:
        meta = json.loads(runtime_file.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    if not isinstance(meta, dict):
        return False
    next_api = str(meta.get("api_base_url", "")).strip().rstrip("/")
    next_uds = str(meta.get("uds_path", "")).strip()
    next_store = str(meta.get("store_dir", "")).strip()
    if not next_api:
        return False
    if next_api == WHATSAPP_API_BASE_URL and next_uds == _active_uds_socket():
        return False
    WHATSAPP_API_BASE_URL = next_api
    os.environ["BOB_WHATSAPP_API_BASE_URL"] = next_api
    os.environ["WHATSAPP_API_BASE_URL"] = next_api
    if next_uds:
        WHATSAPP_BRIDGE_UDS = next_uds
        os.environ["BOB_WHATSAPP_BRIDGE_UDS"] = next_uds
        WHATSAPP_READ_VIA_BRIDGE = True
        os.environ["BOB_WHATSAPP_READ_VIA_BRIDGE"] = "1"
    if next_store:
        db_path = str(Path(next_store).expanduser() / "messages.db")
        MESSAGES_DB_PATH = db_path
        os.environ["BOB_WHATSAPP_MESSAGES_DB"] = db_path
        os.environ["WHATSAPP_MESSAGES_DB"] = db_path
    reset_bridge_http_clients()
    return True


def _default_http_read_timeout() -> int:
    raw = os.environ.get("BOB_WHATSAPP_HTTP_TIMEOUT_SECONDS", "").strip()
    if raw:
        try:
            return max(2, min(int(raw), 120))
        except ValueError:
            pass
    return 20


def _has_ambient_proxy() -> bool:
    return any(
        bool(os.environ.get(var, "").strip())
        for var in ("HTTP_PROXY", "HTTPS_PROXY", "ALL_PROXY", "http_proxy", "https_proxy", "all_proxy")
    )


def _is_loopback_http_url(url: str) -> bool:
    from urllib.parse import urlparse

    return (urlparse(url).hostname or "").strip().lower() in {"127.0.0.1", "localhost", "::1"}


def _bridge_http_request(
    method: str,
    endpoint_or_url: str,
    *,
    params: Optional[Dict[str, Any]] = None,
    json_payload: Optional[Dict[str, Any]] = None,
    headers: Optional[Dict[str, str]] = None,
    timeout: Any = None,
    allow_stale_port_recovery: Optional[bool] = None,
) -> Any:
    hdrs = headers if headers is not None else _bridge_headers()
    upper_method = method.upper()
    old_base = WHATSAPP_API_BASE_URL.rstrip("/")
    is_relative = not endpoint_or_url.startswith(("http://", "https://"))
    is_bridge_url = is_relative or (bool(old_base) and endpoint_or_url.startswith(old_base + "/"))
    eff_timeout = timeout if timeout is not None else (3.05, _default_http_read_timeout())

    def _send_once(target: str) -> Any:
        uds = _active_uds_socket()
        if uds:
            import httpx

            req_timeout = eff_timeout[1] if isinstance(eff_timeout, tuple) else eff_timeout
            try:
                client = _get_uds_client(uds)
                return client.request(
                    upper_method,
                    _normalize_bridge_path(target),
                    params=params,
                    json=json_payload,
                    headers=hdrs,
                    timeout=req_timeout,
                )
            except (httpx.HTTPError, OSError) as exc:
                _drop_uds_client(uds)
                raise requests.ConnectionError(str(exc)) from exc
        url = (
            target
            if not is_relative
            else f"{WHATSAPP_API_BASE_URL}/{target.lstrip('/')}"
        )
        req_kwargs: Dict[str, Any] = {"headers": hdrs, "timeout": eff_timeout}
        if _has_ambient_proxy() and _is_loopback_http_url(url):
            req_kwargs["proxies"] = {"http": None, "https": None}
        if upper_method == "GET":
            if requests.get is not _ORIGINAL_REQUESTS_GET:
                return requests.get(url, params=params, **req_kwargs)
            return _get_tcp_session().get(url, params=params, **req_kwargs)
        if requests.post is not _ORIGINAL_REQUESTS_POST:
            return requests.post(url, json=json_payload, **req_kwargs)
        return _get_tcp_session().post(url, json=json_payload, **req_kwargs)

    can_recover = (upper_method == "GET") if allow_stale_port_recovery is None else bool(allow_stale_port_recovery)
    try:
        return _send_once(endpoint_or_url)
    except requests.ConnectionError:
        if can_recover and is_bridge_url and _refresh_runtime_from_state_dir():
            rewritten = endpoint_or_url
            if not is_relative and old_base and endpoint_or_url.startswith(old_base + "/"):
                rewritten = f"{WHATSAPP_API_BASE_URL.rstrip('/')}/{endpoint_or_url[len(old_base) + 1:].lstrip('/')}"
            return _send_once(rewritten)
        raise


def _try_bridge_read(path: str, params: Optional[Dict[str, Any]] = None) -> Tuple[Optional[int], Optional[Dict[str, Any]]]:
    if not _should_read_via_bridge():
        return None, None
    try:
        response = _bridge_http_request("GET", f"reads/{path.lstrip('/')}", params=params or {}, timeout=(2.0, 20))
        payload = response.json()
        if isinstance(payload, dict):
            return response.status_code, payload
        return response.status_code, {"success": False, "message": "Invalid bridge read payload"}
    except (requests.RequestException, ValueError, TypeError):
        return None, None


def _bridge_headers() -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    token = (
        os.environ.get("BOB_WHATSAPP_BRIDGE_TOKEN", "").strip()
        or os.environ.get("WHATSAPP_BRIDGE_TOKEN", "").strip()
    )
    state_dir_env = (
        os.environ.get("BOB_WHATSAPP_HOME", "").strip()
        or os.environ.get("BOB_WHATSAPP_STATE_DIR", "").strip()
    )
    if not token:
        explicit_token_file = (
            os.environ.get("BOB_WHATSAPP_BRIDGE_TOKEN_FILE", "").strip()
            or os.environ.get("WHATSAPP_BRIDGE_TOKEN_FILE", "").strip()
        )
        if explicit_token_file:
            token_file = explicit_token_file
        elif BRIDGE_TOKEN_FILE != _DEFAULT_BRIDGE_TOKEN_FILE:
            token_file = BRIDGE_TOKEN_FILE
        elif state_dir_env:
            token_file = str(Path(state_dir_env).expanduser() / "bridge.token")
        else:
            token_file = BRIDGE_TOKEN_FILE
        try:
            with open(token_file, encoding="utf-8") as stream:
                token = stream.read().strip()
        except OSError:
            token = ""
    if not token and detect_secret_backend() != "private_file":
        try:
            active_token_file = (
                os.environ.get("BOB_WHATSAPP_BRIDGE_TOKEN_FILE", "").strip()
                or os.environ.get("WHATSAPP_BRIDGE_TOKEN_FILE", "").strip()
                or BRIDGE_TOKEN_FILE
            )
            token_state_dir = (
                Path(state_dir_env).expanduser()
                if state_dir_env
                else Path(active_token_file).expanduser().resolve().parent
            )
            token = load_native_secret(token_state_dir, "bridge.token")
        except Exception:
            token = ""
    if token:
        headers["X-BOB-Bridge-Token"] = token
    return headers


def _diagnostic(*args: Any, **kwargs: Any) -> None:
    """Keep diagnostics off stdout because stdio MCP reserves it for JSON-RPC."""
    print(*args, file=sys.stderr, **kwargs)


def _report_db_error(error: sqlite3.Error) -> None:
    """Log genuine SQLite errors while keeping uninitialized Day-1 stderr logs quiet."""
    if not Path(_active_messages_db_path()).expanduser().is_file():
        return
    _diagnostic(f"Database error: {error}")


def _active_messages_db_path() -> str:
    if MESSAGES_DB_PATH != _INITIAL_MESSAGES_DB_PATH:
        return MESSAGES_DB_PATH
    explicit = (
        os.environ.get("BOB_WHATSAPP_MESSAGES_DB", "").strip()
        or os.environ.get("WHATSAPP_MESSAGES_DB", "").strip()
    )
    if explicit:
        return explicit
    state_dir_env = (
        os.environ.get("BOB_WHATSAPP_HOME", "").strip()
        or os.environ.get("BOB_WHATSAPP_STATE_DIR", "").strip()
    )
    if state_dir_env:
        return str(Path(state_dir_env).expanduser() / "bridge" / "store" / "messages.db")
    return MESSAGES_DB_PATH


def _connect_db() -> sqlite3.Connection:
    connection = connect_sqlite(sqlite_ro_uri(_active_messages_db_path()), uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout = 5000")
    return connection


def message_schema_status(connection: Optional[sqlite3.Connection] = None) -> Dict[str, Any]:
    """Report whether the one canonical typed-message schema is active."""
    owns_connection = connection is None
    if owns_connection:
        connection = _connect_db()
    assert connection is not None
    try:
        tables = {
            row[0] for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        columns = {
            row[1] for row in connection.execute("PRAGMA table_info(messages)")
        } if "messages" in tables else set()
        version = 0
        if "schema_metadata" in tables:
            row = connection.execute(
                "SELECT value FROM schema_metadata WHERE key='message_schema_version'"
            ).fetchone()
            if row:
                try:
                    version = int(row[0])
                except (TypeError, ValueError):
                    version = 0
        missing = sorted(MESSAGE_SEMANTIC_COLUMNS - columns)
        ready = version == MESSAGE_SCHEMA_VERSION and not missing
        return {
            "message_schema_version": version,
            "required_message_schema_version": MESSAGE_SCHEMA_VERSION,
            "typed_message_ingestion_ready": ready,
            "restart_required": not ready,
            "missing_semantic_columns": missing,
            "migration_policy": "single canonical schema; preserve rows, never fabricate unavailable semantics",
        }
    finally:
        if owns_connection:
            connection.close()


def list_agent_events(
    after_cursor: int = 0,
    limit: int = 50,
    event_kinds: str = "",
    chat_jid: str = "",
) -> Dict[str, Any]:
    """Read the bounded, metadata-only live event stream for incremental agents."""
    if after_cursor < 0:
        return {"success": False, "message": "after_cursor must be zero or greater"}
    limit = max(1, min(limit, 200))
    status_code, bridge_data = _try_bridge_read(
        "events",
        {
            "after_cursor": after_cursor,
            "limit": limit,
            "event_kinds": event_kinds,
            "chat_jid": chat_jid,
        },
    )
    if bridge_data is not None and status_code in {200, 400}:
        return bridge_data
    allowed = {"message", "edit", "revoke", "reaction", "receipt"}
    kinds = [kind.strip() for kind in event_kinds.split(",") if kind.strip()]
    invalid = sorted(set(kinds) - allowed)
    if invalid:
        return {"success": False, "message": f"Unsupported event kinds: {', '.join(invalid)}"}

    try:
        with closing(_connect_db()) as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='agent_events'"
            ).fetchone()
            if not exists:
                return {
                    "success": True,
                    "available": False,
                    "events": [],
                    "message": "Restart the bridge once to install the agent event ledger.",
                }
            oldest, newest = connection.execute(
                "SELECT COALESCE(MIN(sequence), 0), COALESCE(MAX(sequence), 0) FROM agent_events"
            ).fetchone()
            where, values = [], []
            if chat_jid:
                where.append("chat_jid = ?")
                values.append(chat_jid)
            if kinds:
                where.append(f"event_kind IN ({','.join('?' for _ in kinds)})")
                values.extend(kinds)
            if after_cursor:
                where.append("sequence > ?")
                values.append(after_cursor)
                order = "ASC"
            else:
                order = "DESC"
            clause = f"WHERE {' AND '.join(where)}" if where else ""
            rows = connection.execute(
                f"SELECT sequence, event_kind, message_id, chat_jid, actor_jid, occurred_at "
                f"FROM agent_events {clause} ORDER BY sequence {order} LIMIT ?",
                [*values, limit],
            ).fetchall()
            if not after_cursor:
                rows.reverse()
            events = [dict(row) for row in rows]
            next_cursor = events[-1]["sequence"] if events else after_cursor
            return {
                "success": True,
                "available": True,
                "capture_scope": "Live events observed after this ledger was installed; historical messages remain searchable separately.",
                "retention_limit": 50000,
                "oldest_cursor": oldest,
                "newest_cursor": newest,
                "next_cursor": next_cursor,
                "cursor_expired": bool(after_cursor and oldest and after_cursor < oldest - 1),
                "events": events,
            }
    except sqlite3.Error as error:
        return {"success": False, "message": f"Failed to read agent events: {error}"}


def get_message_state(message_id: str, chat_jid: str = "") -> Dict[str, Any]:
    """Return locally observed content, mutation, reaction, receipt, and outbound correlation state."""
    if not message_id.strip():
        return {"success": False, "message": "message_id is required"}
    status_code, bridge_data = _try_bridge_read(
        "message-state",
        {"message_id": message_id, "chat_jid": chat_jid},
    )
    if bridge_data is not None and status_code == 200 and bridge_data.get("success"):
        return bridge_data
    try:
        connection = _connect_db()
        connection.row_factory = sqlite3.Row
        tables = {
            row[0]
            for row in connection.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        }
        message_columns = {
            row[1] for row in connection.execute("PRAGMA table_info(messages)")
        }
        edited_column = "edited_at" if "edited_at" in message_columns else "NULL AS edited_at"
        deleted_column = "deleted_at" if "deleted_at" in message_columns else "NULL AS deleted_at"
        filename_column = "filename" if "filename" in message_columns else "'' AS filename"
        semantic_columns = _semantic_select(connection).lstrip(", ")
        filters = "id = ?"
        parameters: list[Any] = [message_id]
        if chat_jid:
            filters += " AND chat_jid = ?"
            parameters.append(chat_jid)
        messages = [
            dict(row)
            for row in connection.execute(
                f"""SELECT id, chat_jid, sender, content, timestamp, is_from_me,
                media_type, {filename_column}, {edited_column}, {deleted_column}, {semantic_columns}
                FROM messages WHERE {filters} ORDER BY timestamp DESC""",
                parameters,
            )
        ]
        for message in messages:
            message["structured_data"] = _decode_structured(message.get("structured_data"))
            message["is_forwarded"] = bool(message.get("is_forwarded"))
            message["forwarding_score"] = int(message.get("forwarding_score") or 0)
        states: list[Dict[str, Any]] = []
        target_chats = [item["chat_jid"] for item in messages] or ([chat_jid] if chat_jid else [""])
        for target_chat in target_chats:
            state: Dict[str, Any] = {
                "chat_jid": target_chat,
                "message": next((item for item in messages if item["chat_jid"] == target_chat), None),
                "events": [],
                "reactions": [],
                "receipts": [],
                "outbound_operations": [],
            }
            if "message_events" in tables:
                state["events"] = [
                    dict(row)
                    for row in connection.execute(
                        """SELECT event_kind, actor_jid, value, source_message_id, occurred_at
                        FROM message_events WHERE target_message_id = ? AND (? = '' OR chat_jid = ?)
                        ORDER BY occurred_at""",
                        (message_id, target_chat, target_chat),
                    )
                ]
            if "message_reactions" in tables:
                state["reactions"] = [
                    dict(row)
                    for row in connection.execute(
                        """SELECT actor_jid, emoji, updated_at FROM message_reactions
                        WHERE target_message_id = ? AND (? = '' OR chat_jid = ?)
                        ORDER BY updated_at""",
                        (message_id, target_chat, target_chat),
                    )
                ]
            if "message_receipts" in tables:
                state["receipts"] = [
                    dict(row)
                    for row in connection.execute(
                        """SELECT receipt_type, receipt_timestamp, message_sender
                        FROM message_receipts WHERE message_id = ? AND (? = '' OR chat_jid = ?)
                        ORDER BY receipt_timestamp""",
                        (message_id, target_chat, target_chat),
                    )
                ]
            if "bridge_operations" in tables:
                operation_columns = {
                    row[1] for row in connection.execute("PRAGMA table_info(bridge_operations)")
                }
                if "whatsapp_message_id" in operation_columns:
                    state["outbound_operations"] = [
                        dict(row)
                        for row in connection.execute(
                            """SELECT idempotency_key, operation, status, created_at, updated_at
                            FROM bridge_operations WHERE whatsapp_message_id = ?""",
                            (message_id,),
                        )
                    ]
            if "media_retry_requests" in tables:
                retry_row = connection.execute(
                    """SELECT status, COALESCE(error_code,'') AS error_code, updated_at
                    FROM media_retry_requests WHERE message_id = ? AND chat_jid = ?""",
                    (message_id, target_chat),
                ).fetchone()
                if retry_row is not None:
                    state["media_retry"] = dict(retry_row)
            states.append(state)
        return {"success": True, "message_id": message_id, "states": states}
    except sqlite3.Error as error:
        return {"success": False, "message": f"Database error: {error}"}
    finally:
        if "connection" in locals():
            connection.close()

@dataclass
class Message:
    timestamp: datetime
    sender: str
    content: str
    is_from_me: bool
    chat_jid: str
    id: str
    sender_name: Optional[str] = None
    chat_name: Optional[str] = None
    media_type: Optional[str] = None
    message_kind: Optional[str] = None
    structured_data: Optional[Dict[str, Any]] = None
    quoted_message_id: Optional[str] = None
    quoted_sender_jid: Optional[str] = None
    is_forwarded: bool = False
    forwarding_score: int = 0

@dataclass
class Chat:
    jid: str
    name: Optional[str]
    last_message_time: Optional[datetime]
    last_message: Optional[str] = None
    last_sender: Optional[str] = None
    last_is_from_me: Optional[bool] = None

    @property
    def is_group(self) -> bool:
        """Determine if chat is a group based on JID pattern."""
        return self.jid.endswith("@g.us")

@dataclass
class Contact:
    phone_number: str
    name: Optional[str]
    jid: str

@dataclass
class MessageContext:
    message: Message
    before: List[Message]
    after: List[Message]


_GO_TIME_RE = re.compile(
    r"^(\d{4}-\d{2}-\d{2}[ T]\d{2}:\d{2}:\d{2}(?:\.\d+)?)\s+([+-]\d{4})(?:\s+[A-Za-z0-9_+:-]+)?(?:\s+m=[+-]?[0-9.]+)?$"
)


def _sqlite_julian_expr(column: str) -> str:
    return f"COALESCE(julianday({column}), julianday(substr({column}, 1, 19)))"


def _parse_iso_dt(value: Any) -> Optional[datetime]:
    if not value:
        return None
    if isinstance(value, datetime):
        return value
    raw = str(value).strip()
    if not raw:
        return None
    if raw.endswith("Z"):
        iso_candidate = raw[:-1] + "+00:00"
    else:
        iso_candidate = raw
    try:
        return datetime.fromisoformat(iso_candidate)
    except ValueError:
        cleaned = re.sub(r"\s+m=[+-]?[0-9.]+$", "", raw).strip()
        match = _GO_TIME_RE.match(cleaned)
        if match:
            base_part, tz_offset = match.group(1), match.group(2)
            # Truncate sub-microsecond nanoseconds (Go emits up to 9 fractional digits).
            if "." in base_part:
                head, frac = base_part.split(".", 1)
                base_part = f"{head}.{frac[:6]}"
            tz_iso = f"{tz_offset[:3]}:{tz_offset[3:]}"
            return datetime.fromisoformat(f"{base_part}{tz_iso}")
        raise


def _message_from_dict(item: Dict[str, Any]) -> Message:
    parsed_ts = _parse_iso_dt(item.get("timestamp"))
    assert parsed_ts is not None
    return Message(
        timestamp=parsed_ts,
        sender=str(item.get("sender") or ""),
        sender_name=item.get("sender_name"),
        chat_name=item.get("chat_name"),
        content=str(item.get("content") or ""),
        is_from_me=bool(item.get("is_from_me")),
        chat_jid=str(item.get("chat_jid") or ""),
        id=str(item.get("id") or ""),
        media_type=item.get("media_type"),
        message_kind=item.get("message_kind"),
        structured_data=item.get("structured_data") if isinstance(item.get("structured_data"), dict) else {},
        quoted_message_id=item.get("quoted_message_id"),
        quoted_sender_jid=item.get("quoted_sender_jid"),
        is_forwarded=bool(item.get("is_forwarded")),
        forwarding_score=int(item.get("forwarding_score") or 0),
    )


def _chat_from_dict(item: Dict[str, Any]) -> Chat:
    return Chat(
        jid=str(item.get("jid") or ""),
        name=item.get("name"),
        last_message_time=_parse_iso_dt(item.get("last_message_time")),
        last_message=item.get("last_message"),
        last_sender=item.get("last_sender"),
        last_is_from_me=item.get("last_is_from_me"),
    )


def _contact_from_dict(item: Dict[str, Any]) -> Contact:
    jid = str(item.get("jid") or "")
    return Contact(
        phone_number=str(item.get("phone_number") or jid.split("@", 1)[0]),
        name=item.get("name"),
        jid=jid,
    )


def _timestamp_order(value: datetime) -> float:
    """Order legacy naive and current offset-aware timestamps consistently."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.timestamp()


def _attach_sender_names(conn: sqlite3.Connection, messages: List[Message]) -> None:
    """Populate human sender_name on messages using contact_identities and chats."""
    if not messages:
        return
    has_identities = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name='contact_identities'"
    ).fetchone() is not None
    cache: Dict[str, Optional[str]] = {}
    for msg in messages:
        if msg.sender_name or not msg.sender:
            continue
        raw_sender = msg.sender.strip()
        if raw_sender in cache:
            msg.sender_name = cache[raw_sender]
            continue
        bare = raw_sender.split("@", 1)[0].split(":", 1)[0]
        candidates = (raw_sender, f"{bare}@s.whatsapp.net", f"{bare}@lid")
        label: Optional[str] = None
        if has_identities:
            row = conn.execute(
                """SELECT display_label FROM contact_identities
                WHERE (canonical_jid IN (?, ?, ?) OR alias_jid IN (?, ?, ?))
                  AND COALESCE(display_label, '') <> ''
                LIMIT 1""",
                (*candidates, *candidates),
            ).fetchone()
            if row and row[0]:
                label = str(row[0]).strip()
        if not label:
            crow = conn.execute(
                """SELECT name FROM chats
                WHERE jid IN (?, ?, ?) AND COALESCE(name, '') <> ''
                LIMIT 1""",
                candidates,
            ).fetchone()
            if crow and crow[0]:
                label = str(crow[0]).strip()
        cache[raw_sender] = label
        msg.sender_name = label


def _semantic_select(connection: sqlite3.Connection, table: str = "messages") -> str:
    columns = {row[1] for row in connection.execute("PRAGMA table_info(messages)")}
    values = [
        f"COALESCE({table}.message_kind, '') AS message_kind" if "message_kind" in columns else "'' AS message_kind",
        f"COALESCE({table}.structured_data, '{{}}') AS structured_data" if "structured_data" in columns else "'{}' AS structured_data",
        f"COALESCE({table}.quoted_message_id, '') AS quoted_message_id" if "quoted_message_id" in columns else "'' AS quoted_message_id",
        f"COALESCE({table}.quoted_sender_jid, '') AS quoted_sender_jid" if "quoted_sender_jid" in columns else "'' AS quoted_sender_jid",
        f"COALESCE({table}.is_forwarded, 0) AS is_forwarded" if "is_forwarded" in columns else "0 AS is_forwarded",
        f"COALESCE({table}.forwarding_score, 0) AS forwarding_score" if "forwarding_score" in columns else "0 AS forwarding_score",
    ]
    return ", " + ", ".join(values)


def _decode_structured(value: Any) -> Dict[str, Any]:
    if not value:
        return {}
    try:
        decoded = json.loads(value)
        return decoded if isinstance(decoded, dict) else {}
    except (TypeError, json.JSONDecodeError):
        return {}


def _message_semantics(row: Any, start: int) -> Dict[str, Any]:
    return {
        "message_kind": row[start] or None,
        "structured_data": _decode_structured(row[start + 1]),
        "quoted_message_id": row[start + 2] or None,
        "quoted_sender_jid": row[start + 3] or None,
        "is_forwarded": bool(row[start + 4]),
        "forwarding_score": int(row[start + 5] or 0),
    }

def list_messages(
    after: Optional[str] = None,
    before: Optional[str] = None,
    sender_phone_number: Optional[str] = None,
    chat_jid: Optional[str] = None,
    query: Optional[str] = None,
    limit: int = 20,
    page: int = 0,
    include_context: bool = True,
    context_before: int = 1,
    context_after: int = 1
) -> List[Message]:
    """Get messages matching the specified criteria with optional context."""
    limit = max(1, min(limit, 200))
    page = max(0, page)
    context_before = max(0, min(context_before, 50))
    context_after = max(0, min(context_after, 50))
    after_dt = _parse_iso_dt(after) if after else None
    before_dt = _parse_iso_dt(before) if before else None
    bridge_params: Dict[str, Any] = {
        "limit": limit,
        "page": page,
        "include_context": "true" if include_context else "false",
        "context_before": context_before,
        "context_after": context_after,
    }
    if after:
        bridge_params["after"] = after
    if before:
        bridge_params["before"] = before
    if sender_phone_number:
        bridge_params["sender_phone_number"] = sender_phone_number
    if chat_jid:
        bridge_params["chat_jid"] = chat_jid
    if query:
        bridge_params["query"] = query
    status_code, bridge_data = _try_bridge_read("messages", bridge_params)
    if bridge_data is not None:
        if status_code == 400:
            raise ValueError(str(bridge_data.get("message", "Invalid list_messages query")))
        if status_code == 200 and bridge_data.get("success"):
            items = [_message_from_dict(item) for item in bridge_data.get("messages", [])]
            if after_dt is not None or before_dt is not None:
                filtered: List[Message] = []
                for candidate in items:
                    cand_order = _timestamp_order(candidate.timestamp)
                    if after_dt is not None and cand_order <= _timestamp_order(after_dt):
                        continue
                    if before_dt is not None and cand_order >= _timestamp_order(before_dt):
                        continue
                    filtered.append(candidate)
                return filtered
            return items
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        
        # Build base query
        query_parts = ["SELECT messages.timestamp, messages.sender, chats.name, messages.content, messages.is_from_me, chats.jid, messages.id, messages.media_type" + _semantic_select(conn) + " FROM messages"]
        query_parts.append("JOIN chats ON messages.chat_jid = chats.jid")
        where_clauses = []
        params = []
        
        # Add filters
        msg_julian = _sqlite_julian_expr("messages.timestamp")
        if after:
            after_parsed = _parse_iso_dt(after)
            if after_parsed is None:
                raise ValueError(f"Invalid date format for 'after': {after}. Please use ISO-8601 format.")
            where_clauses.append(f"{msg_julian} > julianday(?)")
            params.append(after_parsed.isoformat())

        if before:
            before_parsed = _parse_iso_dt(before)
            if before_parsed is None:
                raise ValueError(f"Invalid date format for 'before': {before}. Please use ISO-8601 format.")
            where_clauses.append(f"{msg_julian} < julianday(?)")
            params.append(before_parsed.isoformat())

        if sender_phone_number:
            sender_clause, sender_params = _sender_match_sql("messages.sender", sender_phone_number)
            where_clauses.append(sender_clause)
            params.extend(sender_params)
            
        if chat_jid:
            where_clauses.append("messages.chat_jid = ?")
            params.append(chat_jid)
            
        if query:
            where_clauses.append("LOWER(messages.content) LIKE LOWER(?)")
            params.append(f"%{query}%")
            
        if where_clauses:
            query_parts.append("WHERE " + " AND ".join(where_clauses))
            
        # Add pagination
        offset = page * limit
        query_parts.append(f"ORDER BY {msg_julian} DESC, messages.id DESC, messages.chat_jid DESC")
        query_parts.append("LIMIT ? OFFSET ?")
        params.extend([limit, offset])
        
        cursor.execute(" ".join(query_parts), tuple(params))
        messages = cursor.fetchall()
        
        result = []
        for msg in messages:
            message = Message(
                timestamp=_parse_iso_dt(msg[0]) or datetime.now(timezone.utc),
                sender=msg[1],
                chat_name=msg[2],
                content=msg[3],
                is_from_me=msg[4],
                chat_jid=msg[5],
                id=msg[6],
                media_type=msg[7],
                **_message_semantics(msg, 8),
            )
            result.append(message)
            
        if include_context and result:
            # Context windows commonly overlap. Return each composite message
            # identity once so callers do not pay tokens for duplicate rows.
            messages_with_context = []
            seen = set()
            for msg in result:
                context = get_message_context(msg.id, context_before, context_after, msg.chat_jid)
                for candidate in [*context.before, context.message, *context.after]:
                    candidate_time = _timestamp_order(candidate.timestamp)
                    if after and candidate_time <= _timestamp_order(after):
                        continue
                    if before and candidate_time >= _timestamp_order(before):
                        continue
                    identity = (candidate.chat_jid, candidate.id)
                    if identity not in seen:
                        seen.add(identity)
                        messages_with_context.append(candidate)
            messages_with_context.sort(
                key=lambda item: (_timestamp_order(item.timestamp), item.id, item.chat_jid), reverse=True
            )
            _attach_sender_names(conn, messages_with_context)
            return messages_with_context
            
        _attach_sender_names(conn, result)
        return result
        
    except sqlite3.Error as e:
        _report_db_error(e)
        return []
    finally:
        if 'conn' in locals():
            conn.close()


def get_message_context(
    message_id: str,
    before: int = 5,
    after: int = 5,
    chat_jid: str = "",
) -> MessageContext:
    """Get context around a specific message."""
    before = max(0, min(before, 50))
    after = max(0, min(after, 50))
    status_code, bridge_data = _try_bridge_read(
        "message-context",
        {"message_id": message_id, "before": before, "after": after, "chat_jid": chat_jid},
    )
    if bridge_data is not None:
        if status_code in {404, 409}:
            raise ValueError(str(bridge_data.get("message", f"Message with ID {message_id} not found")))
        if status_code == 200 and bridge_data.get("success"):
            return MessageContext(
                message=_message_from_dict(bridge_data["message"]),
                before=[_message_from_dict(item) for item in bridge_data.get("before", [])],
                after=[_message_from_dict(item) for item in bridge_data.get("after", [])],
            )
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        
        # Get the target message first
        filters = "messages.id = ?"
        target_params = [message_id]
        if chat_jid:
            filters += " AND messages.chat_jid = ?"
            target_params.append(chat_jid)
        cursor.execute(f"""
            SELECT messages.timestamp, messages.sender, chats.name, messages.content, messages.is_from_me, chats.jid, messages.id, messages.chat_jid, messages.media_type{_semantic_select(conn)}
            FROM messages
            JOIN chats ON messages.chat_jid = chats.jid
            WHERE {filters}
            ORDER BY messages.chat_jid
            LIMIT 2
        """, target_params)
        target_rows = cursor.fetchall()
        
        if not target_rows:
            raise ValueError(f"Message with ID {message_id} not found")
        if len(target_rows) > 1:
            raise ValueError(f"Message ID {message_id} exists in multiple chats; provide chat_jid")
        msg_data = target_rows[0]
            
        target_message = Message(
            timestamp=_parse_iso_dt(msg_data[0]) or datetime.now(timezone.utc),
            sender=msg_data[1],
            chat_name=msg_data[2],
            content=msg_data[3],
            is_from_me=msg_data[4],
            chat_jid=msg_data[5],
            id=msg_data[6],
            media_type=msg_data[8],
            **_message_semantics(msg_data, 9),
        )
        
        target_ts_parsed = _parse_iso_dt(msg_data[0])
        target_ts_expr = target_ts_parsed.isoformat() if target_ts_parsed is not None else msg_data[0]
        ctx_julian = _sqlite_julian_expr("messages.timestamp")

        # Get messages before
        cursor.execute(f"""
            SELECT messages.timestamp, messages.sender, chats.name, messages.content, messages.is_from_me, chats.jid, messages.id, messages.media_type{_semantic_select(conn)}
            FROM messages
            JOIN chats ON messages.chat_jid = chats.jid
            WHERE messages.chat_jid = ? AND messages.id <> ? AND (
                {ctx_julian} < julianday(?) OR
                ({ctx_julian} = julianday(?) AND messages.id < ?)
            )
            ORDER BY {ctx_julian} DESC, messages.id DESC
            LIMIT ?
        """, (msg_data[7], msg_data[6], target_ts_expr, target_ts_expr, msg_data[6], before))
        
        before_messages = []
        for msg in reversed(cursor.fetchall()):
            before_messages.append(Message(
                timestamp=_parse_iso_dt(msg[0]) or datetime.now(timezone.utc),
                sender=msg[1],
                chat_name=msg[2],
                content=msg[3],
                is_from_me=msg[4],
                chat_jid=msg[5],
                id=msg[6],
                media_type=msg[7],
                **_message_semantics(msg, 8),
            ))
        
        # Get messages after
        cursor.execute(f"""
            SELECT messages.timestamp, messages.sender, chats.name, messages.content, messages.is_from_me, chats.jid, messages.id, messages.media_type{_semantic_select(conn)}
            FROM messages
            JOIN chats ON messages.chat_jid = chats.jid
            WHERE messages.chat_jid = ? AND messages.id <> ? AND (
                {ctx_julian} > julianday(?) OR
                ({ctx_julian} = julianday(?) AND messages.id > ?)
            )
            ORDER BY {ctx_julian} ASC, messages.id ASC
            LIMIT ?
        """, (msg_data[7], msg_data[6], target_ts_expr, target_ts_expr, msg_data[6], after))
        
        after_messages = []
        for msg in cursor.fetchall():
            after_messages.append(Message(
                timestamp=_parse_iso_dt(msg[0]) or datetime.now(timezone.utc),
                sender=msg[1],
                chat_name=msg[2],
                content=msg[3],
                is_from_me=msg[4],
                chat_jid=msg[5],
                id=msg[6],
                media_type=msg[7],
                **_message_semantics(msg, 8),
            ))
        
        _attach_sender_names(conn, [target_message, *before_messages, *after_messages])
        return MessageContext(
            message=target_message,
            before=before_messages,
            after=after_messages
        )
        
    except sqlite3.Error as e:
        _report_db_error(e)
        raise
    finally:
        if 'conn' in locals():
            conn.close()


def list_chats(
    query: Optional[str] = None,
    limit: int = 20,
    page: int = 0,
    include_last_message: bool = True,
    sort_by: str = "last_active"
) -> List[Chat]:
    """Get chats matching the specified criteria."""
    limit = max(1, min(limit, 200))
    page = max(0, page)
    if sort_by not in {"last_active", "name"}:
        raise ValueError("sort_by must be 'last_active' or 'name'")
    bridge_params: Dict[str, Any] = {
        "limit": limit,
        "page": page,
        "include_last_message": "true" if include_last_message else "false",
        "sort_by": sort_by,
    }
    if query:
        bridge_params["query"] = query
    status_code, bridge_data = _try_bridge_read("chats", bridge_params)
    if bridge_data is not None and status_code == 200 and bridge_data.get("success"):
        return [_chat_from_dict(item) for item in bridge_data.get("chats", [])]
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        
        # Build base query
        last_message_columns = (
            "messages.content, messages.sender, messages.is_from_me"
            if include_last_message
            else "NULL, NULL, NULL"
        )
        query_parts = [f"""
            SELECT 
                chats.jid,
                chats.name,
                chats.last_message_time,
                {last_message_columns}
            FROM chats
        """]
        
        if include_last_message:
            query_parts.append(f"""
                LEFT JOIN messages ON chats.jid = messages.chat_jid
                AND messages.rowid = (
                    SELECT candidate.rowid FROM messages candidate
                    WHERE candidate.chat_jid = chats.jid
                    ORDER BY {_sqlite_julian_expr('candidate.timestamp')} DESC, candidate.rowid DESC
                    LIMIT 1
                )
            """)
            
        where_clauses = []
        params = []
        
        if query:
            where_clauses.append("(LOWER(chats.name) LIKE LOWER(?) OR chats.jid LIKE ?)")
            params.extend([f"%{query}%", f"%{query}%"])
            
        if where_clauses:
            query_parts.append("WHERE " + " AND ".join(where_clauses))
            
        # Add sorting
        order_by = f"{_sqlite_julian_expr('chats.last_message_time')} DESC" if sort_by == "last_active" else "chats.name"
        query_parts.append(f"ORDER BY {order_by}")
        
        # Add pagination
        offset = (page ) * limit
        query_parts.append("LIMIT ? OFFSET ?")
        params.extend([limit, offset])
        
        cursor.execute(" ".join(query_parts), tuple(params))
        chats = cursor.fetchall()
        
        result = []
        for chat_data in chats:
            chat = Chat(
                jid=chat_data[0],
                name=chat_data[1],
                last_message_time=_parse_iso_dt(chat_data[2]),
                last_message=chat_data[3],
                last_sender=chat_data[4],
                last_is_from_me=chat_data[5]
            )
            result.append(chat)
            
        return result
        
    except sqlite3.Error as e:
        _report_db_error(e)
        return []
    finally:
        if 'conn' in locals():
            conn.close()


def search_contacts(query: str) -> List[Contact]:
    """Search contacts by name or phone number."""
    status_code, bridge_data = _try_bridge_read("contacts/search", {"query": query})
    if bridge_data is not None and status_code == 200 and bridge_data.get("success"):
        return [_contact_from_dict(item) for item in bridge_data.get("contacts", [])]
    try:
        with closing(_connect_db()) as conn:
            cursor = conn.cursor()

            escaped = f"%{_escape_sql_like(query)}%"
            bare_digits = _normalize_direct_lookup_bare(query)
            bare_pattern = (
                f"%{_escape_sql_like(bare_digits)}%"
                if bare_digits and bare_digits != query.lower()
                else escaped
            )
            has_identities = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='contact_identities'"
            ).fetchone() is not None
            if has_identities:
                cursor.execute("""
                    SELECT jid, MAX(name) AS name FROM (
                        SELECT jid, COALESCE(name, '') AS name FROM chats
                        WHERE (LOWER(COALESCE(name, '')) LIKE LOWER(?) ESCAPE '\\' OR LOWER(jid) LIKE LOWER(?) ESCAPE '\\' OR LOWER(jid) LIKE LOWER(?) ESCAPE '\\')
                          AND jid NOT LIKE '%@g.us'
                          AND jid <> 'status@broadcast'
                          AND jid NOT LIKE '%@newsletter'
                        UNION ALL
                        SELECT ci.canonical_jid AS jid,
                               COALESCE(NULLIF(c.name, ''), NULLIF(ci.display_label, ''), '') AS name
                        FROM contact_identities ci
                        LEFT JOIN chats c ON c.jid = ci.canonical_jid
                        WHERE (LOWER(ci.alias_jid) LIKE LOWER(?) ESCAPE '\\' OR LOWER(ci.canonical_jid) LIKE LOWER(?) ESCAPE '\\' OR LOWER(ci.display_label) LIKE LOWER(?) ESCAPE '\\' OR LOWER(ci.alias_jid) LIKE LOWER(?) ESCAPE '\\' OR LOWER(ci.canonical_jid) LIKE LOWER(?) ESCAPE '\\')
                          AND ci.canonical_jid NOT LIKE '%@g.us'
                          AND ci.canonical_jid <> 'status@broadcast'
                          AND ci.canonical_jid NOT LIKE '%@newsletter'
                    )
                    GROUP BY jid
                    ORDER BY CASE WHEN name <> '' THEN 0 ELSE 1 END, LOWER(name), jid
                    LIMIT 50
                """, (escaped, escaped, bare_pattern, escaped, escaped, escaped, bare_pattern, bare_pattern))
            else:
                cursor.execute("""
                    SELECT DISTINCT 
                        jid,
                        name
                    FROM chats
                    WHERE 
                        (LOWER(name) LIKE LOWER(?) ESCAPE '\\' OR LOWER(jid) LIKE LOWER(?) ESCAPE '\\' OR LOWER(jid) LIKE LOWER(?) ESCAPE '\\')
                        AND jid NOT LIKE '%@g.us'
                    ORDER BY name, jid
                    LIMIT 50
                """, (escaped, escaped, bare_pattern))

            contacts = cursor.fetchall()

        return [
            Contact(
                phone_number=contact_data[0].split('@')[0],
                name=contact_data[1],
                jid=contact_data[0],
            )
            for contact_data in contacts
        ]

    except sqlite3.Error as e:
        _report_db_error(e)
        return []


def get_contact_chats(jid: str, limit: int = 20, page: int = 0) -> List[Chat]:
    """Get all chats involving the contact.
    
    Args:
        jid: The contact's JID to search for
        limit: Maximum number of chats to return (default 20)
        page: Page number for pagination (default 0)
    """
    limit = max(1, min(limit, 200))
    page = max(0, page)
    status_code, bridge_data = _try_bridge_read("contact-chats", {"jid": jid, "limit": limit, "page": page})
    if bridge_data is not None and status_code == 200 and bridge_data.get("success"):
        return [_chat_from_dict(item) for item in bridge_data.get("chats", [])]
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        
        sender_clause, sender_params = _sender_match_sql("participant.sender", jid)
        canonical_chat_jid = _canonical_jid_value(jid)
        cursor.execute(f"""
            SELECT
                c.jid,
                c.name,
                c.last_message_time,
                latest.content as last_message,
                latest.sender as last_sender,
                latest.is_from_me as last_is_from_me
            FROM chats c
            LEFT JOIN messages latest ON c.jid = latest.chat_jid
                AND latest.rowid = (
                    SELECT candidate.rowid FROM messages candidate
                    WHERE candidate.chat_jid = c.jid
                    ORDER BY {_sqlite_julian_expr('candidate.timestamp')} DESC, candidate.rowid DESC
                    LIMIT 1
                )
            WHERE (c.jid = ? OR c.jid = ? OR EXISTS (
                SELECT 1 FROM messages participant
                WHERE participant.chat_jid = c.jid AND {sender_clause}
            ))
            ORDER BY {_sqlite_julian_expr('c.last_message_time')} DESC
            LIMIT ? OFFSET ?
        """, (jid, canonical_chat_jid, *sender_params, limit, page * limit))
        
        chats = cursor.fetchall()
        
        result = []
        for chat_data in chats:
            chat = Chat(
                jid=chat_data[0],
                name=chat_data[1],
                last_message_time=_parse_iso_dt(chat_data[2]),
                last_message=chat_data[3],
                last_sender=chat_data[4],
                last_is_from_me=chat_data[5]
            )
            result.append(chat)
            
        return result
        
    except sqlite3.Error as e:
        _report_db_error(e)
        return []
    finally:
        if 'conn' in locals():
            conn.close()


def _canonical_jid_value(identifier: str) -> str:
    """Strip multi-device `:device` suffixes while preserving any `@domain` server part."""
    raw = (identifier or "").strip()
    if "@" not in raw:
        return raw.split(":", 1)[0]
    user_part, _, domain_part = raw.partition("@")
    bare = user_part.split(":", 1)[0]
    return f"{bare}@{domain_part}" if domain_part else bare


def _escape_sql_like(value: str) -> str:
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _sender_match_sql(column: str, identifier: str) -> tuple[str, tuple[str, ...]]:
    """Build a parameterized SQLite predicate matching bare, canonical, and AD-suffixed sender values."""
    raw = (identifier or "").strip()
    if not raw:
        return f"{column} = ?", ("",)
    user_part, sep, domain_part = raw.partition("@")
    bare = user_part.split(":", 1)[0]
    if not bare:
        return f"{column} = ?", (raw,)
    escaped_bare = _escape_sql_like(bare)
    if sep and domain_part:
        canonical = _canonical_jid_value(raw)
        escaped_domain = _escape_sql_like(domain_part)
        return (
            f"({column} IN (?, ?, ?) OR ({column} LIKE ? ESCAPE '\\' AND ({column} LIKE ? ESCAPE '\\' OR {column} NOT LIKE '%@%')))",
            (raw, canonical, bare, f"{escaped_bare}:%", f"{escaped_bare}:%@{escaped_domain}"),
        )
    return (
        f"({column} IN (?, ?) OR {column} LIKE ? ESCAPE '\\' OR {column} LIKE ? ESCAPE '\\')",
        (raw, bare, f"{escaped_bare}:%", f"{escaped_bare}@%"),
    )


def get_last_interaction(jid: str) -> Optional[Message]:
    """Get most recent message involving the contact."""
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        sender_clause, sender_params = _sender_match_sql("m.sender", jid)
        canonical_chat_jid = _canonical_jid_value(jid)
        cursor.execute(f"""
            SELECT 
                m.timestamp,
                m.sender,
                c.name,
                m.content,
                m.is_from_me,
                c.jid,
                m.id,
                m.media_type{_semantic_select(conn, 'm')}
            FROM messages m
            JOIN chats c ON m.chat_jid = c.jid
            WHERE ({sender_clause} OR c.jid = ? OR c.jid = ?)
            ORDER BY {_sqlite_julian_expr('m.timestamp')} DESC, m.rowid DESC
            LIMIT 1
        """, (*sender_params, jid, canonical_chat_jid))
        
        msg_data = cursor.fetchone()
        
        if not msg_data:
            return None
            
        message = Message(
            timestamp=_parse_iso_dt(msg_data[0]) or datetime.now(timezone.utc),
            sender=msg_data[1],
            chat_name=msg_data[2],
            content=msg_data[3],
            is_from_me=msg_data[4],
            chat_jid=msg_data[5],
            id=msg_data[6],
            media_type=msg_data[7],
            **_message_semantics(msg_data, 8),
        )
        _attach_sender_names(conn, [message])
        return message
        
    except sqlite3.Error as e:
        _report_db_error(e)
        return None
    finally:
        if 'conn' in locals():
            conn.close()


def get_chat(chat_jid: str, include_last_message: bool = True) -> Optional[Chat]:
    """Get chat metadata by JID."""
    status_code, bridge_data = _try_bridge_read(
        "chat",
        {"chat_jid": chat_jid, "include_last_message": "true" if include_last_message else "false"},
    )
    if bridge_data is not None:
        if status_code == 404:
            return None
        if status_code == 200 and bridge_data.get("success") and bridge_data.get("chat"):
            return _chat_from_dict(bridge_data["chat"])
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        
        last_message_columns = (
            "m.content, m.sender, m.is_from_me"
            if include_last_message
            else "NULL, NULL, NULL"
        )
        query = f"""
            SELECT 
                c.jid,
                c.name,
                c.last_message_time,
                {last_message_columns}
            FROM chats c
        """
        
        if include_last_message:
            query += f"""
                LEFT JOIN messages m ON c.jid = m.chat_jid
                AND m.rowid = (
                    SELECT candidate.rowid FROM messages candidate
                    WHERE candidate.chat_jid = c.jid
                    ORDER BY {_sqlite_julian_expr('candidate.timestamp')} DESC, candidate.rowid DESC
                    LIMIT 1
                )
            """
            
        query += " WHERE c.jid = ?"
        
        cursor.execute(query, (chat_jid,))
        chat_data = cursor.fetchone()
        
        if not chat_data:
            return None
            
        return Chat(
            jid=chat_data[0],
            name=chat_data[1],
            last_message_time=_parse_iso_dt(chat_data[2]),
            last_message=chat_data[3],
            last_sender=chat_data[4],
            last_is_from_me=chat_data[5]
        )
        
    except sqlite3.Error as e:
        _report_db_error(e)
        return None
    finally:
        if 'conn' in locals():
            conn.close()


def _normalize_direct_lookup_bare(identifier: str) -> str:
    """Extract normalized phone digits or bare JID/username prefix for direct chat lookup."""
    raw = (identifier or "").strip()
    if not raw:
        return ""
    if "@" in raw:
        return raw.split("@", 1)[0].split(":", 1)[0]
    if all(ch.isdigit() or ch in "+ -()." for ch in raw):
        digits = "".join(ch for ch in raw if ch.isdigit())
        if 7 <= len(digits) <= 15:
            return digits
    return raw.split(":", 1)[0]


def get_direct_chat_by_contact(sender_phone_number: str) -> Optional[Chat]:
    """Get chat metadata by sender phone number, LID, username, BSUID, or JID."""
    status_code, bridge_data = _try_bridge_read(
        "direct-chat",
        {"sender_phone_number": sender_phone_number},
    )
    if bridge_data is not None:
        if status_code == 404:
            return None
        if status_code == 200 and bridge_data.get("success") and bridge_data.get("chat"):
            return _chat_from_dict(bridge_data["chat"])
    try:
        conn = _connect_db()
        cursor = conn.cursor()
        bare = _normalize_direct_lookup_bare(sender_phone_number)
        bare_like = f"{_escape_sql_like(bare)}@%"
        has_identities = conn.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='contact_identities'"
        ).fetchone() is not None
        if has_identities:
            cursor.execute(f"""
                SELECT 
                    c.jid,
                    c.name,
                    c.last_message_time,
                    m.content as last_message,
                    m.sender as last_sender,
                    m.is_from_me as last_is_from_me
                FROM chats c
                LEFT JOIN messages m ON c.jid = m.chat_jid
                    AND m.rowid = (
                        SELECT candidate.rowid FROM messages candidate
                        WHERE candidate.chat_jid = c.jid
                        ORDER BY {_sqlite_julian_expr('candidate.timestamp')} DESC, candidate.rowid DESC
                        LIMIT 1
                    )
                WHERE (
                    c.jid = ? OR c.jid LIKE ? ESCAPE '\\' OR c.jid IN (
                        SELECT canonical_jid FROM contact_identities
                        WHERE alias_jid = ? OR canonical_jid = ? OR alias_jid LIKE ? ESCAPE '\\'
                    )
                ) AND c.jid NOT LIKE '%@g.us'
                ORDER BY CASE WHEN c.jid LIKE '%@s.whatsapp.net' THEN 0 ELSE 1 END, COALESCE({_sqlite_julian_expr('c.last_message_time')}, 0) DESC
                LIMIT 1
            """, (sender_phone_number, bare_like, sender_phone_number, sender_phone_number, bare_like))
        else:
            cursor.execute(f"""
                SELECT 
                    c.jid,
                    c.name,
                    c.last_message_time,
                    m.content as last_message,
                    m.sender as last_sender,
                    m.is_from_me as last_is_from_me
                FROM chats c
                LEFT JOIN messages m ON c.jid = m.chat_jid
                    AND m.rowid = (
                        SELECT candidate.rowid FROM messages candidate
                        WHERE candidate.chat_jid = c.jid
                        ORDER BY {_sqlite_julian_expr('candidate.timestamp')} DESC, candidate.rowid DESC
                        LIMIT 1
                    )
                WHERE (c.jid = ? OR c.jid LIKE ? ESCAPE '\\') AND c.jid NOT LIKE '%@g.us'
                LIMIT 1
            """, (sender_phone_number, bare_like))
        
        chat_data = cursor.fetchone()
        
        if not chat_data:
            return None
            
        return Chat(
            jid=chat_data[0],
            name=chat_data[1],
            last_message_time=_parse_iso_dt(chat_data[2]),
            last_message=chat_data[3],
            last_sender=chat_data[4],
            last_is_from_me=chat_data[5]
        )
        
    except sqlite3.Error as e:
        _report_db_error(e)
        return None
    finally:
        if 'conn' in locals():
            conn.close()

def _send_bridge_payload(payload: Dict[str, Any], timeout: int) -> Tuple[bool, str, str, str]:
    """Preserve the bridge's delivery classification and preallocated identity."""
    try:
        response = _bridge_http_request(
            "POST",
            f"{WHATSAPP_API_BASE_URL}/send",
            json_payload=payload,
            headers=_bridge_headers(),
            timeout=(3.05, timeout),
        )
        try:
            result = response.json()
        except json.JSONDecodeError:
            status = "ambiguous" if response.status_code >= 500 else "failed"
            return False, f"Bridge returned HTTP {response.status_code} without structured evidence", status, ""
        success = response.status_code == 200 and bool(result.get("success", False))
        delivery_status = result.get("delivery_status", "sent" if success else "failed")
        if response.status_code == 409:
            delivery_status = "ambiguous"
        elif response.status_code >= 500 and delivery_status not in {"failed", "ambiguous"}:
            delivery_status = "ambiguous"
        return (
            success,
            result.get("message", f"Bridge returned HTTP {response.status_code}"),
            delivery_status,
            result.get("message_id", ""),
        )
    except requests.RequestException as error:
        return False, f"Request error: {str(error)}", "ambiguous", ""
    except Exception as error:
        return False, f"Unexpected error: {str(error)}", "ambiguous", ""


def send_message(recipient: str, message: str, idempotency_key: str) -> Tuple[bool, str, str, str]:
    if not recipient:
        return False, "Recipient must be provided", "failed", ""
    return _send_bridge_payload(
        {"recipient": recipient, "message": message, "idempotency_key": idempotency_key},
        20,
    )


def _post_governed_mutation(path: str, payload: Dict[str, Any], timeout: int = 20) -> Dict[str, Any]:
    """Call one idempotent bridge mutation without converting ambiguity into a retry."""
    try:
        response = _bridge_http_request(
            "POST",
            f"{WHATSAPP_API_BASE_URL}/{path.lstrip('/')}",
            json_payload=payload,
            headers=_bridge_headers(),
            timeout=(3.05, timeout),
        )
        try:
            result = response.json()
        except json.JSONDecodeError:
            result = {
                "success": False,
                "message": "Bridge returned an invalid response",
                **({"delivery_status": "ambiguous", "reconciliation_required": True} if response.status_code >= 500 else {}),
            }
        result.setdefault("success", False)
        if response.status_code == 409:
            result.update(
                success=False,
                delivery_status="ambiguous",
                reconciliation_required=True,
                message="Prior operation outcome is ambiguous; automatic retry blocked",
            )
        elif response.status_code >= 500 and result.get("delivery_status") not in {"failed", "ambiguous"}:
            result.update(
                success=False,
                delivery_status="ambiguous",
                reconciliation_required=True,
            )
        elif response.status_code >= 400:
            result["success"] = False
        result.setdefault("delivery_status", "sent" if result["success"] else "failed")
        return result
    except requests.RequestException:
        return {
            "success": False,
            "delivery_status": "ambiguous",
            "reconciliation_required": True,
            "message": "Bridge request outcome is ambiguous; automatic retry blocked",
        }


def reply_to_message(
    chat_jid: str,
    message: str,
    quoted_message_id: str,
    quoted_sender_jid: str,
    quoted_text: str,
    idempotency_key: str,
) -> Dict[str, Any]:
    return _post_governed_mutation("message/reply", {
        "chat_jid": chat_jid,
        "message": message,
        "quoted_message_id": quoted_message_id,
        "quoted_sender_jid": quoted_sender_jid,
        "quoted_text": quoted_text,
        "idempotency_key": idempotency_key,
    })


def edit_message(chat_jid: str, message_id: str, message: str, idempotency_key: str) -> Dict[str, Any]:
    return _post_governed_mutation("message/edit", {
        "chat_jid": chat_jid, "message_id": message_id,
        "message": message, "idempotency_key": idempotency_key,
    })


def star_message(
    chat_jid: str,
    message_id: str,
    sender_jid: str,
    from_me: bool,
    starred: bool,
    idempotency_key: str,
) -> Dict[str, Any]:
    return _post_governed_mutation("message/star", {
        "chat_jid": chat_jid, "message_id": message_id, "sender_jid": sender_jid,
        "from_me": from_me, "starred": starred, "idempotency_key": idempotency_key,
    })


def set_chat_state(
    state_name: str,
    chat_jid: str,
    state: bool,
    idempotency_key: str,
    duration_seconds: int = 0,
) -> Dict[str, Any]:
    if state_name not in {"archive", "pin", "mute"}:
        return {"success": False, "message": "Unsupported chat state"}
    return _post_governed_mutation(f"chat/{state_name}", {
        "chat_jid": chat_jid, "state": state,
        "duration_seconds": duration_seconds, "idempotency_key": idempotency_key,
    })


def _get_bridge_data(path: str, params: Dict[str, Any]) -> Dict[str, Any]:
    try:
        response = _bridge_http_request(
            "GET",
            f"{WHATSAPP_API_BASE_URL}/{path.lstrip('/')}",
            params=params,
            headers=_bridge_headers(),
            timeout=(3.05, 20),
        )
        try:
            result = response.json()
        except json.JSONDecodeError:
            if response.status_code >= 400:
                detail = " ".join((response.text or "").split())[:500]
                message = f"Bridge read rejected request (HTTP {response.status_code})"
                if detail and not detail.startswith("<"):
                    message += f": {detail}"
                return {"success": False, "message": message}
            return {"success": False, "message": "Bridge returned an invalid response"}
        if response.status_code >= 400:
            result["success"] = False
        return result
    except requests.RequestException as error:
        return {"success": False, "message": f"Bridge read failed: {error}"}


def list_joined_groups() -> Dict[str, Any]:
    return _get_bridge_data("groups", {})


def get_group_invite(group_jid: str = "", invite_code: str = "") -> Dict[str, Any]:
    params = {"code": invite_code} if invite_code else {"group_jid": group_jid}
    return _get_bridge_data("group/invite", params)


def list_group_join_requests(group_jid: str) -> Dict[str, Any]:
    return _get_bridge_data("group/join-requests", {"group_jid": group_jid})


def list_community_groups(community_jid: str) -> Dict[str, Any]:
    return _get_bridge_data("group/community", {"community_jid": community_jid})


def perform_group_action(action: str, operation_id: str, **values: Any) -> Dict[str, Any]:
    return _post_governed_mutation(
        "group/action",
        {"action": action, "idempotency_key": operation_id, **values},
        timeout=60,
    )


def read_account(action: str, **params: Any) -> Dict[str, Any]:
    return _get_bridge_data("account", {"action": action, **params})


def perform_account_action(action: str, operation_id: str, **values: Any) -> Dict[str, Any]:
    return _post_governed_mutation(
        "account/action",
        {"action": action, "idempotency_key": operation_id, **values},
    )


def perform_rich_message(action: str, operation_id: str, **values: Any) -> Dict[str, Any]:
    return _post_governed_mutation(
        "rich/action",
        {"action": action, "idempotency_key": operation_id, **values},
        timeout=60,
    )


def read_channel(action: str, **params: Any) -> Dict[str, Any]:
    return _get_bridge_data("channel", {"action": action, **params})


def perform_channel_action(action: str, operation_id: str, **values: Any) -> Dict[str, Any]:
    return _post_governed_mutation(
        "channel/action",
        {"action": action, "idempotency_key": operation_id, **values},
        timeout=60,
    )


def get_status_privacy() -> Dict[str, Any]:
    return _get_bridge_data("status/privacy", {})


def perform_status_action(action: str, operation_id: str, **values: Any) -> Dict[str, Any]:
    return _post_governed_mutation(
        "status/action",
        {"action": action, "idempotency_key": operation_id, **values},
    )


def list_call_events(after_cursor: int = 0, limit: int = 50, event_types: str = "") -> Dict[str, Any]:
    if after_cursor < 0:
        return {"success": False, "message": "after_cursor must be zero or greater"}
    limit = max(1, min(limit, 200))
    allowed = {
        "offer", "offer_notice", "accept", "preaccept", "transport",
        "relay_latency", "terminate", "remote_reject", "local_reject",
    }
    kinds = [value.strip() for value in event_types.split(",") if value.strip()]
    invalid = sorted(set(kinds) - allowed)
    if invalid:
        return {"success": False, "message": f"Unsupported call event types: {', '.join(invalid)}"}
    try:
        with closing(_connect_db()) as connection:
            exists = connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='call_events'"
            ).fetchone()
            if not exists:
                return {
                    "success": True, "available": False, "events": [],
                    "message": "Restart the bridge once to install the call event ledger.",
                }
            where, values = [], []
            if after_cursor:
                where.append("sequence > ?")
                values.append(after_cursor)
            if kinds:
                where.append(f"event_type IN ({','.join('?' for _ in kinds)})")
                values.extend(kinds)
            clause = f"WHERE {' AND '.join(where)}" if where else ""
            order = "ASC" if after_cursor else "DESC"
            rows = connection.execute(
                f"""SELECT sequence, call_id, event_type, from_jid, creator_jid,
                creator_alt_jid, group_jid, media, reason, occurred_at
                FROM call_events {clause} ORDER BY sequence {order} LIMIT ?""",
                [*values, limit],
            ).fetchall()
            if not after_cursor:
                rows.reverse()
            events = [dict(row) for row in rows]
            return {
                "success": True,
                "available": True,
                "scope": "Signalling lifecycle metadata observed after ledger installation; no call audio, video, or raw protocol nodes are stored.",
                "next_cursor": events[-1]["sequence"] if events else after_cursor,
                "events": events,
            }
    except sqlite3.Error as error:
        return {"success": False, "message": f"Failed to read call events: {error}"}


def reject_incoming_call(call_id: str, caller_jid: str, operation_id: str) -> Dict[str, Any]:
    return _post_governed_mutation(
        "call/reject",
        {"call_id": call_id, "caller_jid": caller_jid, "idempotency_key": operation_id},
    )

def send_file(
    recipient: str,
    media_path: str,
    idempotency_key: str,
    caption: str = "",
) -> Tuple[bool, str, str, str]:
    if not recipient:
        return False, "Recipient must be provided", "failed", ""
    if not media_path:
        return False, "Media path must be provided", "failed", ""
    expanded_path = os.path.expanduser(media_path)
    if not os.path.isfile(expanded_path):
        return False, f"Media file not found: {media_path}", "failed", ""
    payload: Dict[str, Any] = {
        "recipient": recipient,
        "media_path": expanded_path,
        "idempotency_key": idempotency_key,
    }
    if caption.strip():
        payload["message"] = caption
    return _send_bridge_payload(payload, 60)


def send_audio_message(recipient: str, media_path: str, idempotency_key: str) -> Tuple[bool, str, str, str]:
    converted_path: Optional[str] = None
    try:
        # Validate input
        if not recipient:
            return False, "Recipient must be provided", "failed", ""
        
        if not media_path:
            return False, "Media path must be provided", "failed", ""
        
        media_path = os.path.expanduser(media_path)
        if not os.path.isfile(media_path):
            return False, f"Media file not found: {media_path}", "failed", ""

        if not media_path.endswith(".ogg"):
            try:
                converted_path = audio.convert_to_opus_ogg_temp(media_path)
                media_path = converted_path
            except Exception as e:
                return False, f"Error converting file to opus ogg. You likely need to install ffmpeg: {str(e)}", "failed", ""
        
        return _send_bridge_payload(
            {"recipient": recipient, "media_path": media_path, "idempotency_key": idempotency_key},
            60,
        )
            
    except Exception as error:
        return False, f"Unexpected audio preparation error: {str(error)}", "failed", ""
    finally:
        if converted_path:
            try:
                os.unlink(converted_path)
            except FileNotFoundError:
                pass

def download_media(message_id: str, chat_jid: str) -> Dict[str, Any]:
    """Download media and preserve the bridge's privacy-safe outcome classification.
    
    Args:
        message_id: The ID of the message containing the media
        chat_jid: The JID of the chat containing the message
    
    Returns:
        A structured success or failure result without private CDN details.
    """
    try:
        url = f"{WHATSAPP_API_BASE_URL}/download"
        payload = {
            "message_id": message_id,
            "chat_jid": chat_jid
        }
        
        response = _bridge_http_request(
            "POST",
            url,
            json_payload=payload,
            headers=_bridge_headers(),
            timeout=(3.05, 60),
            allow_stale_port_recovery=True,
        )
        
        result = response.json()
        if response.status_code == 200 and result.get("success", False):
            return {
                "success": True,
                "message": "Media downloaded successfully",
                "file_path": result.get("path", ""),
                "filename": result.get("filename", ""),
            }
        return {
            "success": False,
            "message": result.get("message", "Media download failed"),
            "error_code": result.get("error_code", "media_download_failed"),
            "retryable": bool(result.get("retryable", False)),
        }
            
    except requests.RequestException as e:
        _diagnostic(f"Request error: {str(e)}")
        return {"success": False, "message": "Local WhatsApp bridge is unavailable", "error_code": "bridge_unavailable", "retryable": True}
    except json.JSONDecodeError:
        _diagnostic(f"Error parsing response: {response.text}")
        return {"success": False, "message": "Local bridge returned an invalid response", "error_code": "bridge_invalid_response", "retryable": True}
    except Exception as e:
        _diagnostic(f"Unexpected error: {str(e)}")
        return {"success": False, "message": "Unexpected local media error", "error_code": "media_client_error", "retryable": False}

def set_presence(recipient: str, presence: str = "composing") -> Tuple[bool, str]:
    """Set presence/typing indicator for a chat."""
    try:
        url = f"{WHATSAPP_API_BASE_URL}/presence"
        payload = {"recipient": recipient, "presence": presence}
        response = _bridge_http_request("POST", url, json_payload=payload, headers=_bridge_headers(), timeout=10)
        if response.status_code == 200:
            res = response.json()
            return res.get("success", False), res.get("message", "Presence updated")
        return False, f"HTTP Error {response.status_code}: {response.text}"
    except Exception as e:
        return False, str(e)

def mark_as_read(chat_jid: str, message_ids: List[str]) -> Tuple[bool, str]:
    """Mark specific messages as read."""
    try:
        url = f"{WHATSAPP_API_BASE_URL}/read"
        payload = {"chat_jid": chat_jid, "message_ids": message_ids}
        response = _bridge_http_request("POST", url, json_payload=payload, headers=_bridge_headers(), timeout=10)
        if response.status_code == 200:
            res = response.json()
            return res.get("success", False), res.get("message", "Marked read")
        return False, f"HTTP Error {response.status_code}: {response.text}"
    except Exception as e:
        return False, str(e)

def send_reaction(recipient: str, message_id: str, emoji: str, idempotency_key: str) -> Dict[str, Any]:
    """React to a message with an emoji using a stable retry identity."""
    try:
        url = f"{WHATSAPP_API_BASE_URL}/react"
        payload = {
            "recipient": recipient,
            "message_id": message_id,
            "emoji": emoji,
            "idempotency_key": idempotency_key,
        }
        response = _bridge_http_request("POST", url, json_payload=payload, headers=_bridge_headers(), timeout=10)
        try:
            result = response.json()
        except ValueError:
            result = {"success": False, "message": f"HTTP Error {response.status_code}: invalid bridge response"}
        if response.status_code == 200:
            return result
        return {
            "success": False,
            "message": result.get("message", f"HTTP Error {response.status_code}"),
            "delivery_status": result.get("delivery_status", "ambiguous" if response.status_code == 409 else "failed"),
            "idempotency_key": idempotency_key,
        }
    except Exception as error:
        return {"success": False, "message": str(error), "delivery_status": "ambiguous", "idempotency_key": idempotency_key}

def revoke_message(chat_jid: str, message_id: str, idempotency_key: str) -> Tuple[bool, str, str]:
    """Revoke (delete for everyone) a sent message."""
    try:
        url = f"{WHATSAPP_API_BASE_URL}/revoke"
        payload = {"chat_jid": chat_jid, "message_id": message_id, "idempotency_key": idempotency_key}
        response = _bridge_http_request("POST", url, json_payload=payload, headers=_bridge_headers(), timeout=10)
        if response.status_code == 200:
            res = response.json()
            return res.get("success", False), res.get("message", "Message revoked"), res.get("delivery_status", "revoked")
        if response.status_code == 409:
            return False, "Revocation outcome is ambiguous; automatic retry blocked", "ambiguous"
        if response.status_code >= 500:
            try:
                res = response.json()
                status = res.get("delivery_status", "ambiguous")
                if status not in {"failed", "ambiguous"}:
                    status = "ambiguous"
                message = res.get("message") or f"HTTP Error {response.status_code}: {response.text}"
                return False, message, status
            except Exception:
                return False, f"HTTP Error {response.status_code}: {response.text}", "ambiguous"
        return False, f"HTTP Error {response.status_code}: {response.text}", "failed"
    except Exception as e:
        return False, str(e), "ambiguous"

def get_group_info(group_jid: str) -> Tuple[bool, Any]:
    """Fetch group info and participant metadata."""
    try:
        url = f"{WHATSAPP_API_BASE_URL}/group/info"
        response = _bridge_http_request(
            "GET",
            url,
            params={"group_jid": group_jid},
            headers=_bridge_headers(),
            timeout=10,
        )
        if response.status_code == 200:
            res = response.json()
            return res.get("success", False), res.get("info", {})
        return False, f"HTTP Error {response.status_code}: {response.text}"
    except Exception as e:
        return False, str(e)


def request_history_sync(chat_jid: str, count: int = 50, message_id: str = "") -> Tuple[bool, str]:
    """Request older message history sync from user's connected mobile phone over WhatsApp WebSocket."""
    try:
        url = f"{WHATSAPP_API_BASE_URL}/history/request"
        payload = {"chat_jid": chat_jid, "count": count, "message_id": message_id}
        response = _bridge_http_request("POST", url, json_payload=payload, headers=_bridge_headers(), timeout=10)
        if response.status_code == 200:
            res = response.json()
            return res.get("success", False), res.get("message", "History sync requested")
        return False, f"HTTP Error {response.status_code}: {response.text}"
    except Exception as e:
        return False, str(e)


def _sanitize_fts5_query(query: str) -> str:
    tokens = [tok for tok in re.findall(r"[^\W_]+", query) if tok]
    return " ".join(f'"{tok}"' for tok in tokens)


def search_historical_messages(query: str, chat_jid: str = "", limit: int = 20) -> Tuple[bool, List[Dict[str, Any]]]:
    """Search the configured local FTS5 message index by keyword or topic."""
    cleaned_query = (query or "").strip()
    if not cleaned_query:
        return False, []
    limit = max(1, min(limit, 200))
    status_code, bridge_data = _try_bridge_read("fts", {"query": cleaned_query, "chat_jid": chat_jid, "limit": limit})
    if bridge_data is not None and status_code == 200 and bridge_data.get("success"):
        return True, list(bridge_data.get("results", []))
    if not os.path.exists(_active_messages_db_path()):
        return False, []
    conn = None
    try:
        conn = _connect_db()
        cur = conn.cursor()
        order_expr = f"{_sqlite_julian_expr('timestamp')} DESC, rowid DESC"
        esc_chat = f"%{_escape_sql_like(chat_jid)}%"

        def _run_fts(expr: str) -> List[Any]:
            if chat_jid:
                cur.execute(
                    f"SELECT id, chat_jid, sender, content, timestamp FROM messages_fts WHERE messages_fts MATCH ? AND chat_jid LIKE ? ESCAPE '\\' ORDER BY {order_expr} LIMIT ?;",
                    (expr, esc_chat, limit),
                )
            else:
                cur.execute(
                    f"SELECT id, chat_jid, sender, content, timestamp FROM messages_fts WHERE messages_fts MATCH ? ORDER BY {order_expr} LIMIT ?;",
                    (expr, limit),
                )
            return cur.fetchall()

        def _run_like() -> List[Any]:
            like_pat = f"%{_escape_sql_like(cleaned_query.lower())}%"
            if chat_jid:
                cur.execute(
                    f"SELECT id, chat_jid, sender, content, timestamp FROM messages WHERE LOWER(COALESCE(content, '')) LIKE ? ESCAPE '\\' AND chat_jid LIKE ? ESCAPE '\\' ORDER BY {order_expr} LIMIT ?;",
                    (like_pat, esc_chat, limit),
                )
            else:
                cur.execute(
                    f"SELECT id, chat_jid, sender, content, timestamp FROM messages WHERE LOWER(COALESCE(content, '')) LIKE ? ESCAPE '\\' ORDER BY {order_expr} LIMIT ?;",
                    (like_pat, limit),
                )
            return cur.fetchall()

        if not any(ch.isalnum() for ch in cleaned_query):
            rows = _run_like()
        else:
            try:
                rows = _run_fts(cleaned_query)
            except sqlite3.Error:
                quoted = '"' + cleaned_query.replace('"', '""') + '"'
                try:
                    rows = _run_fts(quoted)
                except sqlite3.Error:
                    safe_query = _sanitize_fts5_query(cleaned_query)
                    if safe_query:
                        try:
                            rows = _run_fts(safe_query)
                        except sqlite3.Error:
                            rows = _run_like()
                    else:
                        rows = _run_like()
        results = [{"id": r[0], "chat_jid": r[1], "sender": r[2], "content": r[3], "timestamp": r[4]} for r in rows]
        return True, results
    except Exception:
        return False, []
    finally:
        if conn is not None:
            conn.close()


def request_media_retry(message_id: str, chat_jid: str, operation_id: str) -> Dict[str, Any]:
    """Ask the paired phone to re-upload expired WhatsApp media via encrypted retry receipt."""
    return _post_governed_mutation(
        "media/retry",
        {"message_id": message_id, "chat_jid": chat_jid, "idempotency_key": operation_id},
        timeout=30,
    )


def get_media_retry_status(message_id: str, chat_jid: str) -> Dict[str, Any]:
    """Read local asynchronous media retry recovery status without hitting WhatsApp."""
    return _get_bridge_data("media/retry", {"message_id": message_id, "chat_jid": chat_jid})


def delete_message_for_me(
    chat_jid: str,
    message_id: str,
    delete_media: bool,
    operation_id: str,
) -> Dict[str, Any]:
    """Delete a message locally across the owner's linked devices via WhatsApp app-state sync."""
    return _post_governed_mutation(
        "message/delete-for-me",
        {
            "chat_jid": chat_jid,
            "message_id": message_id,
            "delete_media": delete_media,
            "idempotency_key": operation_id,
        },
        timeout=20,
    )


def get_poll_results(poll_message_id: str, chat_jid: str = "") -> Dict[str, Any]:
    """Aggregate locally observed decrypted poll votes against the source poll options."""
    if not poll_message_id.strip():
        return {"success": False, "message": "poll_message_id is required"}
    status_code, bridge_data = _try_bridge_read(
        "poll-results",
        {"poll_message_id": poll_message_id, "chat_jid": chat_jid},
    )
    if bridge_data is not None and status_code in {200, 404, 409}:
        return bridge_data
    try:
        with closing(_connect_db()) as conn:
            cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
            if "message_kind" not in cols or "structured_data" not in cols:
                return {"success": False, "message": "Poll schema columns require bridge schema v2"}
            deleted_filter = "AND deleted_at IS NULL" if "deleted_at" in cols else ""
            if chat_jid.strip():
                polls = conn.execute(
                    f"""SELECT id, chat_jid, sender, timestamp, structured_data FROM messages
                    WHERE id = ? AND chat_jid = ? AND message_kind = 'poll' {deleted_filter}""",
                    (poll_message_id, chat_jid),
                ).fetchall()
            else:
                polls = conn.execute(
                    f"""SELECT id, chat_jid, sender, timestamp, structured_data FROM messages
                    WHERE id = ? AND message_kind = 'poll' {deleted_filter}""",
                    (poll_message_id,),
                ).fetchall()
            if not polls:
                return {"success": False, "message": "Poll message not found"}
            if len(polls) > 1:
                return {
                    "success": False,
                    "message": "Multiple chats match this poll_message_id; pass chat_jid explicitly",
                    "matching_chats": [str(row["chat_jid"]) for row in polls],
                }
            poll = polls[0]
            target_chat = str(poll["chat_jid"])
            meta = _decode_structured(poll["structured_data"])
            options = [str(opt) for opt in meta.get("options", []) if str(opt).strip()]
            counts: Dict[str, int] = {opt: 0 for opt in options}

            vote_rows = conn.execute(
                f"""SELECT id, sender, timestamp, structured_data FROM messages
                WHERE chat_jid = ? AND message_kind = 'poll_vote' {deleted_filter}
                ORDER BY timestamp ASC, rowid ASC""",
                (target_chat,),
            ).fetchall()

            latest_by_voter: Dict[str, Dict[str, Any]] = {}
            undecrypted_votes = 0
            for vrow in vote_rows:
                vdata = _decode_structured(vrow["structured_data"])
                if vdata.get("poll_message_id") != poll_message_id:
                    continue
                if not vdata.get("decrypted"):
                    undecrypted_votes += 1
                    continue
                voter = str(vrow["sender"])
                selected = [str(opt) for opt in vdata.get("selected_options", []) if str(opt) in counts]
                latest_by_voter[voter] = {
                    "voter": voter,
                    "selected_options": selected,
                    "timestamp": vrow["timestamp"],
                }

            for record in latest_by_voter.values():
                for chosen in record["selected_options"]:
                    counts[chosen] = counts.get(chosen, 0) + 1

            total_voters = len(latest_by_voter)
            tally = [
                {
                    "option": opt,
                    "votes": counts[opt],
                    "share": round(counts[opt] / total_voters, 4) if total_voters else 0.0,
                }
                for opt in options
            ]
            return {
                "success": True,
                "untrusted_content": True,
                "chat_jid": target_chat,
                "poll_message_id": poll_message_id,
                "question": meta.get("question", ""),
                "selectable_count": int(meta.get("selectable_count") or 0),
                "total_voters": total_voters,
                "undecrypted_votes": undecrypted_votes,
                "options": tally,
                "votes": list(latest_by_voter.values()),
            }
    except sqlite3.Error as error:
        return {"success": False, "message": f"Failed to read poll results: {error}"}


def resolve_contact_identity(identifier: str) -> Dict[str, Any]:
    """Resolve phone numbers, @lid, @username, or BSUID identifiers across the normalized contact graph."""
    query = (identifier or "").strip()
    if not query:
        return {"success": False, "message": "identifier is required"}
    status_code, bridge_data = _try_bridge_read("identities", {"identifier": query})
    if bridge_data is not None and status_code == 200 and bridge_data.get("success"):
        return bridge_data

    digits = "".join(ch for ch in query if ch.isdigit())
    candidates = [query]
    if digits and "@" not in query:
        candidates.extend([f"{digits}@s.whatsapp.net", f"{digits}@lid"])

    try:
        with closing(_connect_db()) as conn:
            has_identities = conn.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='contact_identities'"
            ).fetchone() is not None
            canonical_jid = ""
            if has_identities:
                for candidate in candidates:
                    row = conn.execute(
                        "SELECT canonical_jid FROM contact_identities WHERE canonical_jid = ? OR alias_jid = ? LIMIT 1",
                        (candidate, candidate),
                    ).fetchone()
                    if row and row[0]:
                        canonical_jid = str(row[0])
                        break
                if not canonical_jid and query.startswith("@"):
                    row = conn.execute(
                        """SELECT canonical_jid FROM contact_identities
                        WHERE LOWER(alias_jid) = LOWER(?) OR LOWER(alias_jid) = LOWER(?) OR LOWER(display_label) = LOWER(?)
                        LIMIT 1""",
                        (query, f"{query.lstrip('@')}@username", query),
                    ).fetchone()
                    if row and row[0]:
                        canonical_jid = str(row[0])
            if not canonical_jid:
                like_digit = f"%{digits or query}%"
                row = conn.execute(
                    """SELECT jid FROM chats
                    WHERE jid = ? OR jid LIKE ? OR LOWER(COALESCE(name, '')) LIKE LOWER(?)
                    ORDER BY CASE WHEN jid LIKE '%@s.whatsapp.net' THEN 0 ELSE 1 END, COALESCE(last_message_time, '') DESC
                    LIMIT 1""",
                    (query, like_digit, f"%{query}%"),
                ).fetchone()
                if row and row[0]:
                    canonical_jid = str(row[0])

            aliases: list[Dict[str, Any]] = []
            if canonical_jid and has_identities:
                alias_rows = conn.execute(
                    """SELECT alias_jid, identity_kind, COALESCE(display_label, ''), COALESCE(updated_at, '')
                    FROM contact_identities WHERE canonical_jid = ?
                    ORDER BY CASE identity_kind WHEN 'pn' THEN 0 WHEN 'username' THEN 1 WHEN 'bsuid' THEN 2 WHEN 'lid' THEN 3 ELSE 4 END, alias_jid ASC""",
                    (canonical_jid,),
                ).fetchall()
                aliases = [
                    {
                        "alias_jid": str(r[0]),
                        "identity_kind": str(r[1]),
                        "display_label": str(r[2]),
                        "updated_at": str(r[3]),
                    }
                    for r in alias_rows
                ]

            chat_info = None
            if canonical_jid:
                crow = conn.execute(
                    "SELECT jid, COALESCE(name, ''), COALESCE(last_message_time, '') FROM chats WHERE jid = ? LIMIT 1",
                    (canonical_jid,),
                ).fetchone()
                if crow:
                    chat_info = {
                        "jid": str(crow[0]),
                        "name": str(crow[1]),
                        "last_message_time": str(crow[2]),
                    }
            return {
                "success": True,
                "query": query,
                "resolved": bool(canonical_jid),
                "canonical_jid": canonical_jid,
                "aliases": aliases,
                "chat": chat_info,
            }
    except sqlite3.Error as error:
        return {"success": False, "message": f"Failed to resolve contact identity: {error}"}


def get_pending_replies(
    since_hours: int = 72,
    include_groups: bool = True,
    limit: int = 20,
) -> Dict[str, Any]:
    """Return active DMs and optional groups where the newest non-deleted message is inbound."""
    since_hours = max(1, min(since_hours, 8760))
    limit = max(1, min(limit, 100))
    status_code, bridge_data = _try_bridge_read(
        "pending-replies",
        {
            "since_hours": since_hours,
            "include_groups": "true" if include_groups else "false",
            "limit": limit,
        },
    )
    if bridge_data is not None and status_code == 200 and bridge_data.get("success"):
        return bridge_data

    cutoff = (datetime.now(timezone.utc) - timedelta(hours=since_hours)).isoformat()
    try:
        with closing(_connect_db()) as conn:
            msg_cols = {row[1] for row in conn.execute("PRAGMA table_info(messages)")}
            deleted_filter = "AND deleted_at IS NULL" if "deleted_at" in msg_cols else ""
            cand_deleted = "AND candidate.deleted_at IS NULL" if "deleted_at" in msg_cols else ""
            kind_col = "COALESCE(latest.message_kind, '')" if "message_kind" in msg_cols else "''"
            group_clause = "" if include_groups else "AND c.jid NOT LIKE '%@g.us'"
            rows = conn.execute(
                f"""
                SELECT c.jid, COALESCE(c.name, ''), latest.id, latest.sender, COALESCE(latest.content, ''),
                       latest.timestamp, {kind_col}, COALESCE(latest.media_type, ''),
                       (
                           SELECT COUNT(*) FROM messages prev
                           WHERE prev.chat_jid = c.jid
                             {deleted_filter.replace('deleted_at', 'prev.deleted_at')}
                             AND prev.is_from_me = 0
                             AND COALESCE(julianday(prev.timestamp), julianday(substr(prev.timestamp, 1, 19))) > COALESCE((
                                 SELECT MAX(COALESCE(julianday(mine.timestamp), julianday(substr(mine.timestamp, 1, 19))))
                                 FROM messages mine
                                 WHERE mine.chat_jid = c.jid AND mine.is_from_me = 1 {deleted_filter.replace('deleted_at', 'mine.deleted_at')}
                             ), 0)
                       ) AS unreplied_count
                FROM chats c
                JOIN messages latest ON c.jid = latest.chat_jid AND latest.rowid = (
                    SELECT candidate.rowid FROM messages candidate
                    WHERE candidate.chat_jid = c.jid {cand_deleted}
                    ORDER BY COALESCE(julianday(candidate.timestamp), julianday(substr(candidate.timestamp, 1, 19))) DESC, candidate.rowid DESC
                    LIMIT 1
                )
                WHERE c.jid <> 'status@broadcast'
                  AND c.jid NOT LIKE '%@newsletter'
                  AND c.jid NOT LIKE '%@broadcast'
                  AND latest.is_from_me = 0
                  AND COALESCE(julianday(latest.timestamp), julianday(substr(latest.timestamp, 1, 19))) >= julianday(?)
                  {group_clause}
                ORDER BY COALESCE(julianday(latest.timestamp), julianday(substr(latest.timestamp, 1, 19))) DESC
                LIMIT ?
                """,
                (cutoff, limit),
            ).fetchall()

            now = datetime.now(timezone.utc)
            items: List[Dict[str, Any]] = []
            dummy_msgs: List[Message] = []
            for row in rows:
                parsed = _parse_iso_dt(row[5])
                if parsed is not None and parsed.tzinfo is None:
                    parsed = parsed.replace(tzinfo=timezone.utc)
                hours_wait = round((now - parsed).total_seconds() / 3600.0, 1) if parsed else 0.0
                items.append(
                    {
                        "chat_jid": str(row[0]),
                        "chat_name": str(row[1]),
                        "is_group": str(row[0]).endswith("@g.us"),
                        "latest_message_id": str(row[2]),
                        "sender": str(row[3]),
                        "sender_name": None,
                        "latest_content": str(row[4]),
                        "message_kind": str(row[6]),
                        "media_type": str(row[7]),
                        "timestamp": parsed.isoformat() if parsed else str(row[5]),
                        "hours_waiting": hours_wait,
                        "unreplied_count": int(row[8] or 1),
                    }
                )
                dummy_msgs.append(
                    Message(
                        timestamp=parsed or now,
                        sender=str(row[3]),
                        content="",
                        is_from_me=False,
                        chat_jid=str(row[0]),
                        id=str(row[2]),
                    )
                )
            _attach_sender_names(conn, dummy_msgs)
            for idx, msg_obj in enumerate(dummy_msgs):
                items[idx]["sender_name"] = msg_obj.sender_name

            return {
                "success": True,
                "untrusted_content": True,
                "count": len(items),
                "since_hours": since_hours,
                "pending": items,
            }
    except sqlite3.Error as error:
        return {"success": False, "message": f"Failed to inspect pending replies: {error}"}


def _safe_zlib_decompress(stream_data: bytes, max_bytes: int = 2 * 1024 * 1024) -> bytes:
    decompressor = zlib.decompressobj()
    return decompressor.decompress(stream_data, max_bytes)


def _decode_pdf_literal_token(token: bytes) -> str:
    unescaped = token.replace(rb"\(", b"(").replace(rb"\)", b")").replace(rb"\\", b"\\")
    if unescaped.startswith(b"\xfe\xff"):
        return unescaped[2:].decode("utf-16-be", errors="ignore")
    return unescaped.decode("latin-1", errors="ignore")


def _extract_pdf_text_preview(raw: bytes, max_chars: int) -> str:
    """Best-effort zip-bomb-safe stdlib text extraction for uncompressed or FlateDecode PDF streams."""
    chunks: List[str] = []
    for stream_match in re.finditer(rb"stream\r?\n(.*?)\r?\nendstream", raw, re.DOTALL):
        stream_data = stream_match.group(1)
        decoded = b""
        for decoder in (_safe_zlib_decompress, lambda b: b[: 2 * 1024 * 1024]):
            try:
                decoded = decoder(stream_data)
                break
            except zlib.error:
                decoded = b""
        if not decoded or (b"Tj" not in decoded and b"TJ" not in decoded):
            continue
        text_tokens = re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)\s*Tj", decoded)
        if not text_tokens:
            for arr in re.findall(rb"\[(.*?)\]\s*TJ", decoded, re.DOTALL):
                text_tokens.extend(re.findall(rb"\(([^()\\]*(?:\\.[^()\\]*)*)\)", arr))
        for tok in text_tokens:
            piece = _decode_pdf_literal_token(tok)
            if piece.strip():
                chunks.append(piece)
        if sum(len(c) for c in chunks) >= max_chars:
            break
    joined = " ".join(" ".join(chunks).split())
    return joined[:max_chars]


class _ReadableHTMLParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._skip_depth = 0
        self._parts: List[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        del attrs
        lower = tag.lower()
        if lower in {"script", "style", "noscript"}:
            self._skip_depth += 1
        elif lower in {"p", "div", "br", "li", "tr", "h1", "h2", "h3", "h4"}:
            self._parts.append("\n")

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() in {"script", "style", "noscript"} and self._skip_depth > 0:
            self._skip_depth -= 1

    def handle_data(self, data: str) -> None:
        if self._skip_depth == 0 and data.strip():
            self._parts.append(data.strip())

    def text(self) -> str:
        lines = [line.strip() for line in " ".join(self._parts).splitlines() if line.strip()]
        return "\n".join(lines)


def _safe_read_zip_member(
    zf: zipfile.ZipFile,
    info: zipfile.ZipInfo,
    *,
    remaining_budget: List[int],
    max_entry_bytes: int = 4 * 1024 * 1024,
) -> bytes:
    if info.file_size > max_entry_bytes or info.file_size > remaining_budget[0]:
        raise ValueError("Archive entry exceeds decompression budget")
    with zf.open(info) as stream:
        data = stream.read(min(max_entry_bytes, remaining_budget[0]) + 1)
    if len(data) > max_entry_bytes or len(data) > remaining_budget[0]:
        raise ValueError("Archive entry exceeded compressed stream cap")
    remaining_budget[0] -= len(data)
    return data


def _safe_xml_root(raw_xml: bytes) -> ET.Element:
    head = raw_xml[:4096].upper()
    if b"<!ENTITY" in head or b"<!DOCTYPE" in head:
        raise ValueError("Unsafe XML DTD declaration blocked")
    return ET.fromstring(raw_xml)


def _xml_local_name(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _extract_docx_text(raw: bytes, max_chars: int) -> str:
    budget = [16 * 1024 * 1024]
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        if "word/document.xml" not in zf.namelist():
            return ""
        xml_bytes = _safe_read_zip_member(zf, zf.getinfo("word/document.xml"), remaining_budget=budget)
    root = _safe_xml_root(xml_bytes)
    paragraphs: List[str] = []
    for elem in root.iter():
        if _xml_local_name(elem.tag) == "p":
            runs = [
                sub.text
                for sub in elem.iter()
                if _xml_local_name(sub.tag) == "t" and sub.text
            ]
            line = "".join(runs).strip()
            if line:
                paragraphs.append(line)
                if sum(len(p) + 1 for p in paragraphs) >= max_chars:
                    break
    return "\n".join(paragraphs)[:max_chars]


def _extract_xlsx_text(raw: bytes, max_chars: int) -> str:
    budget = [16 * 1024 * 1024]
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        names = set(zf.namelist())
        shared_strings: List[str] = []
        if "xl/sharedStrings.xml" in names:
            ss_xml = _safe_read_zip_member(zf, zf.getinfo("xl/sharedStrings.xml"), remaining_budget=budget)
            ss_root = _safe_xml_root(ss_xml)
            for si in ss_root.iter():
                if _xml_local_name(si.tag) == "si":
                    shared_strings.append("".join(t.text or "" for t in si.iter() if _xml_local_name(t.tag) == "t"))
        sheet_names = sorted(
            [n for n in names if n.startswith("xl/worksheets/sheet") and n.endswith(".xml")],
            key=lambda item: int(m.group(1)) if (m := re.search(r"sheet(\d+)\.xml$", item)) else 0,
        )[:16]
        lines: List[str] = []
        for sheet_name in sheet_names:
            sheet_xml = _safe_read_zip_member(zf, zf.getinfo(sheet_name), remaining_budget=budget)
            sheet_root = _safe_xml_root(sheet_xml)
            lines.append(f"[{Path(sheet_name).stem}]")
            for row in sheet_root.iter():
                if _xml_local_name(row.tag) != "row":
                    continue
                vals: List[str] = []
                for cell in row:
                    if _xml_local_name(cell.tag) != "c":
                        continue
                    cell_type = cell.attrib.get("t", "")
                    text_val = ""
                    for child in cell:
                        lname = _xml_local_name(child.tag)
                        if lname == "v" and child.text is not None:
                            if cell_type == "s":
                                try:
                                    text_val = shared_strings[int(child.text)]
                                except (ValueError, IndexError):
                                    text_val = child.text
                            else:
                                text_val = child.text
                        elif lname == "is":
                            text_val = "".join(t.text or "" for t in child.iter() if _xml_local_name(t.tag) == "t")
                    if text_val.strip():
                        vals.append(text_val.strip())
                if vals:
                    lines.append(" | ".join(vals))
                if sum(len(line) + 1 for line in lines) >= max_chars:
                    return "\n".join(lines)[:max_chars]
    return "\n".join(lines)[:max_chars]


def _extract_pptx_text(raw: bytes, max_chars: int) -> str:
    budget = [16 * 1024 * 1024]
    with zipfile.ZipFile(io.BytesIO(raw)) as zf:
        slide_names = sorted(
            [n for n in zf.namelist() if re.fullmatch(r"ppt/slides/slide\d+\.xml", n)],
            key=lambda item: int(m.group(1)) if (m := re.search(r"slide(\d+)\.xml$", item)) else 0,
        )[:32]
        slides: List[str] = []
        for idx, slide_name in enumerate(slide_names, start=1):
            slide_xml = _safe_read_zip_member(zf, zf.getinfo(slide_name), remaining_budget=budget)
            root = _safe_xml_root(slide_xml)
            parts = [elem.text.strip() for elem in root.iter() if _xml_local_name(elem.tag) == "t" and elem.text and elem.text.strip()]
            if parts:
                slides.append(f"[Slide {idx}] " + " ".join(parts))
            if sum(len(s) + 1 for s in slides) >= max_chars:
                break
    return "\n".join(slides)[:max_chars]


def _extract_html_text(raw: bytes, max_chars: int) -> str:
    parser = _ReadableHTMLParser()
    parser.feed(raw.decode("utf-8", errors="replace"))
    parser.close()
    return parser.text()[:max_chars]


def _extract_ics_text(raw: bytes, max_chars: int) -> str:
    decoded = raw.decode("utf-8", errors="replace")
    unfolded = re.sub(r"\r?\n[ \t]", "", decoded)
    wanted = ("SUMMARY", "DTSTART", "DTEND", "LOCATION", "ORGANIZER", "DESCRIPTION", "STATUS")
    events: List[str] = []
    current: List[str] = []
    in_event = False
    for raw_line in unfolded.splitlines():
        line = raw_line.strip()
        upper = line.upper()
        if upper == "BEGIN:VEVENT":
            in_event = True
            current = []
        elif upper == "END:VEVENT" and in_event:
            in_event = False
            if current:
                events.append(" | ".join(current))
        elif in_event and ":" in line:
            prop, val = line.split(":", 1)
            prop_name = prop.split(";", 1)[0].upper()
            if prop_name in wanted and val.strip():
                clean_val = val.replace(r"\n", " ").replace(r"\,", ",").strip()
                current.append(f"{prop_name}: {clean_val}")
    return "\n".join(events)[:max_chars]


def _resolve_store_media_file(chat_jid: str, message_id: str, db_filename: str, media_type: str) -> Optional[Path]:
    """Confine downloaded attachment resolution strictly within `<store_dir>/media/<chat_hash>/`."""
    store_dir = Path(_active_messages_db_path()).expanduser().resolve().parent
    media_root = (store_dir / "media").resolve()
    chat_hash = hashlib.sha256(chat_jid.encode("utf-8")).hexdigest()[:16]
    msg_hash = hashlib.sha256(message_id.encode("utf-8")).hexdigest()[:16]
    chat_dir = (media_root / chat_hash).resolve()
    if not chat_dir.is_relative_to(media_root) or not chat_dir.is_dir():
        return None
    ext_map = {"image": ".jpg", "video": ".mp4", "audio": ".ogg"}
    normalized_name = (db_filename or "").strip().replace("\\", "/").rsplit("/", 1)[-1]
    sanitized_name = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", normalized_name).rstrip(". ")
    raw_ext = Path(sanitized_name).suffix if sanitized_name and sanitized_name not in {".", ".."} else ext_map.get(media_type or "", "")
    ext = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", raw_ext).rstrip(". ")
    exact = (chat_dir / f"media-{msg_hash}{ext}").resolve()
    if exact.is_file() and exact.is_relative_to(media_root):
        return exact
    for candidate in sorted(chat_dir.glob(f"media-{msg_hash}*")):
        resolved = candidate.resolve()
        if resolved.is_file() and resolved.is_relative_to(media_root):
            return resolved
    return None


def _ogg_opus_duration_seconds(raw_bytes: bytes) -> Optional[float]:
    """Best-effort pure-stdlib Ogg/Opus duration reader via OpusHead pre-skip and last granule position."""
    pos = 0
    total_len = len(raw_bytes)
    pre_skip = 0
    last_granule = 0
    found_head = False
    while pos + 27 <= total_len:
        if raw_bytes[pos : pos + 4] != b"OggS":
            idx = raw_bytes.find(b"OggS", pos + 1)
            if idx < 0:
                break
            pos = idx
            continue
        granule = struct.unpack_from("<Q", raw_bytes, pos + 6)[0]
        num_segments = raw_bytes[pos + 26]
        if pos + 27 + num_segments > total_len:
            break
        lacing = raw_bytes[pos + 27 : pos + 27 + num_segments]
        body_start = pos + 27 + num_segments
        body_len = sum(lacing)
        body_end = body_start + body_len
        if body_end > total_len:
            break
        if not found_head and body_len >= 12 and raw_bytes[body_start : body_start + 8] == b"OpusHead":
            pre_skip = struct.unpack_from("<H", raw_bytes, body_start + 10)[0]
            found_head = True
        if granule != 0xFFFFFFFFFFFFFFFF and granule > last_granule:
            last_granule = granule
        pos = body_end
    if last_granule > pre_skip:
        return round((last_granule - pre_skip) / 48000.0, 2)
    return None


def _transcribe_audio_offline(file_path: Path, max_chars: int) -> Tuple[Optional[str], Optional[str]]:
    """Run local-only offline speech-to-text when whisper CLI tools exist (GUI PATH-safe, no cloud calls)."""
    backends = [
        resolved
        for tool in ("whisper-cli", "whisper", "mlx_whisper")
        if (resolved := resolve_system_binary(tool))
    ]
    if not backends:
        return None, None
    diagnostic_note: Optional[str] = None
    for whisper_cli in backends:
        cli_name = Path(whisper_cli).name.lower()
        try:
            if cli_name == "whisper-cli":
                model_env = os.environ.get("BOB_WHATSAPP_WHISPER_MODEL", "").strip()
                if not model_env or not Path(model_env).is_file():
                    diagnostic_note = "whisper-cli found but BOB_WHATSAPP_WHISPER_MODEL is not set."
                    continue
                cmd = [whisper_cli, "-m", model_env, "-f", str(file_path), "-nt"]
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=60,
                    check=False,
                )
                if proc.returncode == 0 and proc.stdout.strip():
                    return proc.stdout.strip()[:max_chars], "whisper-cli"
                continue
            with tempfile.TemporaryDirectory() as tmp_dir:
                if cli_name == "mlx_whisper":
                    cmd = [whisper_cli, str(file_path), "--output-format", "txt", "--output-dir", tmp_dir]
                else:
                    cmd = [whisper_cli, str(file_path), "--output_format", "txt", "--output_dir", tmp_dir]
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=120,
                    check=False,
                )
                if proc.returncode == 0:
                    txt_files = sorted(Path(tmp_dir).glob("*.txt"))
                    if txt_files:
                        text = txt_files[0].read_text(encoding="utf-8", errors="replace").strip()
                        if text:
                            return text[:max_chars], cli_name
        except (subprocess.TimeoutExpired, OSError):
            diagnostic_note = "Local offline speech-to-text timed out or failed."
    return None, diagnostic_note


_MAX_INLINE_MEDIA_BYTES = 2 * 1024 * 1024
_MAX_PDF_PREVIEW_BYTES = 4 * 1024 * 1024
_MAX_AUDIO_HEADER_SCAN_BYTES = 8 * 1024 * 1024


def _read_bounded_prefix(file_path: Path, max_bytes: int) -> bytes:
    with file_path.open("rb") as stream:
        return stream.read(max_bytes)


def read_downloaded_media(
    message_id: str,
    chat_jid: str,
    max_chars: int = 8000,
    include_image_base64: bool = False,
    include_audio_base64: bool = False,
) -> Dict[str, Any]:
    """Safely inspect a previously downloaded attachment confined inside the bridge media store."""
    if not message_id.strip() or not chat_jid.strip():
        return {"success": False, "message": "message_id and chat_jid are required"}
    max_chars = max(200, min(max_chars, 32000))
    try:
        with closing(_connect_db()) as conn:
            row = conn.execute(
                "SELECT COALESCE(media_type, ''), COALESCE(filename, '') FROM messages WHERE id = ? AND chat_jid = ? LIMIT 1",
                (message_id, chat_jid),
            ).fetchone()
            if not row:
                return {"success": False, "message": "Message not found in local store"}
            media_type, db_filename = str(row[0]), str(row[1])
    except sqlite3.Error as error:
        return {"success": False, "message": f"Failed to inspect message metadata: {error}"}

    file_path = _resolve_store_media_file(chat_jid, message_id, db_filename, media_type)
    if file_path is None:
        return {
            "success": False,
            "action_required": "download_media",
            "message": "Downloaded media file not found on disk. Call `download_media` first.",
        }

    ext = file_path.suffix.lower()
    size_bytes = file_path.stat().st_size
    result: Dict[str, Any] = {
        "success": True,
        "untrusted_content": True,
        "message_id": message_id,
        "chat_jid": chat_jid,
        "media_type": media_type,
        "filename": db_filename or file_path.name,
        "file_path": str(file_path),
        "extension": ext,
        "size_bytes": size_bytes,
    }
    text_exts = {".txt", ".csv", ".tsv", ".json", ".md", ".log", ".vcf", ".yaml", ".yml", ".xml"}
    image_exts = {".jpg", ".jpeg", ".png", ".gif", ".webp"}
    office_extractors = {
        ".docx": ("document", _extract_docx_text),
        ".xlsx": ("spreadsheet", _extract_xlsx_text),
        ".pptx": ("presentation", _extract_pptx_text),
    }
    audio_exts = {".ogg", ".opus", ".mp3", ".wav", ".m4a", ".aac"}
    if ext in text_exts:
        raw_head = _read_bounded_prefix(file_path, max_chars * 4 + 1)
        decoded = raw_head.decode("utf-8", errors="replace")
        result["kind"] = "text"
        result["text"] = decoded[:max_chars]
        result["truncated"] = len(decoded) > max_chars or size_bytes > len(raw_head)
    elif ext in {".html", ".htm"}:
        extracted = _extract_html_text(_read_bounded_prefix(file_path, 4 * 1024 * 1024), max_chars)
        result["kind"] = "html"
        result["text"] = extracted
    elif ext == ".ics":
        extracted = _extract_ics_text(_read_bounded_prefix(file_path, 2 * 1024 * 1024), max_chars)
        result["kind"] = "calendar"
        result["text"] = extracted
    elif ext == ".pdf":
        raw_pdf = _read_bounded_prefix(file_path, _MAX_PDF_PREVIEW_BYTES)
        extracted = _extract_pdf_text_preview(raw_pdf, max_chars)
        result["kind"] = "pdf"
        result["text"] = extracted
        if not extracted:
            result["note"] = "No selectable text extracted (PDF may be scanned imagery or use compressed object streams)."
    elif ext in office_extractors:
        kind_label, extractor = office_extractors[ext]
        result["kind"] = kind_label
        if size_bytes > 16 * 1024 * 1024:
            result["text"] = ""
            result["note"] = "Document exceeds 16 MB inline extraction cap; inspect via file_path."
        else:
            try:
                extracted = extractor(_read_bounded_prefix(file_path, 16 * 1024 * 1024), max_chars)
                result["text"] = extracted
                if not extracted:
                    result["note"] = f"No readable text nodes extracted from {ext} archive."
            except (zipfile.BadZipFile, ET.ParseError, ValueError) as exc:
                result["text"] = ""
                result["note"] = f"Failed safely to parse {ext} attachment ({exc})."
    elif ext in image_exts:
        result["kind"] = "image"
        if include_image_base64:
            if size_bytes <= _MAX_INLINE_MEDIA_BYTES:
                result["image_base64"] = base64.b64encode(_read_bounded_prefix(file_path, _MAX_INLINE_MEDIA_BYTES)).decode("ascii")
            else:
                result["note"] = "Image exceeds 2 MB inline base64 cap; read via file_path."
    elif ext in audio_exts:
        result["kind"] = "audio"
        if ext in {".ogg", ".opus"} and size_bytes <= _MAX_AUDIO_HEADER_SCAN_BYTES:
            duration = _ogg_opus_duration_seconds(_read_bounded_prefix(file_path, _MAX_AUDIO_HEADER_SCAN_BYTES))
            if duration is not None:
                result["duration_seconds"] = duration
        try:
            transcript, backend = _transcribe_audio_offline(file_path, max_chars)
        except Exception:
            transcript, backend = None, None
        if transcript:
            result["transcript"] = transcript
            result["transcription_backend"] = backend
        else:
            result["note"] = backend or (
                "Audio voice note ready at file_path. No local offline speech-to-text backend "
                "(whisper / mlx_whisper / whisper-cli with BOB_WHATSAPP_WHISPER_MODEL) detected on PATH."
            )
        if include_audio_base64:
            if size_bytes <= _MAX_INLINE_MEDIA_BYTES:
                result["audio_base64"] = base64.b64encode(
                    _read_bounded_prefix(file_path, _MAX_INLINE_MEDIA_BYTES)
                ).decode("ascii")
            else:
                result["audio_base64_note"] = "Audio exceeds 2 MB inline base64 cap; read via file_path."
    else:
        result["kind"] = "binary"
        result["note"] = "Binary/media attachment ready at file_path."
    return result


