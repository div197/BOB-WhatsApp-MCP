"""Per-owner policy, draft queue, outbox, and tamper-evident audit controls for BOB WhatsApp MCP."""

from __future__ import annotations

from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime, time, timedelta, timezone
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
import sys
from typing import Any, Iterator, Literal
import uuid

from bob_whatsapp_mcp.paths import (
    checkpoint_and_optimize_sqlite,
    create_private_secret_file,
    default_state_dir,
    ensure_private_dir,
    ensure_private_file,
    sqlite_connection,
)
from bob_whatsapp_mcp.secrets_store import detect_secret_backend, load_native_secret


Capability = Literal["read", "write", "destructive"]
ZERO_HASH = "0" * 64


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _canonical(value: dict[str, Any]) -> bytes:
    return json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()


def resolve_state_dir() -> Path:
    return default_state_dir()


def resolve_runtime_api_base_url(state_dir: Path, configured_url: str) -> str:
    """Resolve the live bridge API base URL, honoring env, active runtime metadata, or profile."""
    explicit_env = os.environ.get("BOB_WHATSAPP_API_BASE_URL", "").strip() or os.environ.get(
        "WHATSAPP_API_BASE_URL", ""
    ).strip()
    if explicit_env:
        return explicit_env.rstrip("/")

    runtime_file = state_dir / "bridge.runtime.json"
    if runtime_file.is_file():
        try:
            metadata = json.loads(runtime_file.read_text(encoding="utf-8"))
            base_url = str(metadata.get("api_base_url", "")).strip()
            if base_url:
                return base_url.rstrip("/")
        except (OSError, ValueError, TypeError):
            pass

    return configured_url.rstrip("/")


def _parse_non_negative_int(value: Any, fallback: int = 0) -> int:
    if isinstance(value, bool) or value is None:
        return max(0, fallback)
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return max(0, fallback)
    return max(0, parsed)


def _fail_closed_profile(defaults: OwnerProfile, state_dir: Path, *, warning: str) -> OwnerProfile:
    print(f"[bob-whatsapp] WARNING: {warning}; enforcing fail-closed policy.", file=sys.stderr)
    return OwnerProfile(
        profile_id=defaults.profile_id,
        owner_name=defaults.owner_name,
        messages_db=defaults.messages_db,
        bridge_api_base_url=resolve_runtime_api_base_url(state_dir, defaults.bridge_api_base_url),
        capabilities={"read": False, "write": False, "destructive": False},
        toolset=defaults.toolset,
        require_confirmation=True,
        require_approved_draft_for_messages=True,
        allowed_recipients=(),
        blocked_recipients=(),
        quiet_hours=None,
        max_external_mutations_per_day=defaults.max_external_mutations_per_day,
        min_seconds_between_external_sends=defaults.min_seconds_between_external_sends,
    )
@dataclass(frozen=True)
class OwnerProfile:
    profile_id: str
    owner_name: str
    messages_db: str
    bridge_api_base_url: str
    capabilities: dict[str, bool]
    toolset: str = "core"
    require_confirmation: bool = True
    require_approved_draft_for_messages: bool = True
    allowed_recipients: tuple[str, ...] = ()
    blocked_recipients: tuple[str, ...] = ()
    quiet_hours: tuple[str, str] | None = None
    max_external_mutations_per_day: int = 50
    min_seconds_between_external_sends: int = 0

    @classmethod
    def defaults(cls) -> "OwnerProfile":
        state_dir = resolve_state_dir()
        port = os.environ.get("BOB_WHATSAPP_PORT", "8080").strip() or "8080"
        default_url = f"http://127.0.0.1:{port}/api"
        api_base_url = (
            os.environ.get("BOB_WHATSAPP_API_BASE_URL", "").strip()
            or os.environ.get("WHATSAPP_API_BASE_URL", "").strip()
            or default_url
        ).rstrip("/")
        messages_db = (
            os.environ.get("BOB_WHATSAPP_MESSAGES_DB", "").strip()
            or os.environ.get("WHATSAPP_MESSAGES_DB", "").strip()
            or str(state_dir / "bridge" / "store" / "messages.db")
        )
        toolset = os.environ.get("BOB_WHATSAPP_TOOLSET", "core").strip() or "core"
        raw_interval = os.environ.get("BOB_WHATSAPP_MIN_SEND_INTERVAL", "0").strip() or "0"
        return cls(
            profile_id=os.environ.get("BOB_WHATSAPP_PROFILE_ID") or os.environ.get("WHATSAPP_PROFILE_ID", "default"),
            owner_name=os.environ.get("BOB_WHATSAPP_OWNER_NAME") or os.environ.get("WHATSAPP_OWNER_NAME", "the local user"),
            messages_db=messages_db,
            bridge_api_base_url=api_base_url,
            capabilities={"read": True, "write": True, "destructive": False},
            toolset=toolset,
            min_seconds_between_external_sends=_parse_non_negative_int(raw_interval, 0),
        )


class RuntimeControl:
    """Loads one owner's policy and records every authorization decision."""

    def __init__(self, profile: OwnerProfile, state_dir: Path):
        self.profile = profile
        self.state_dir = state_dir
        self.control_path = state_dir / "control.db"
        self.audit_key_path = state_dir / "audit.key"

    @classmethod
    def from_environment(cls) -> "RuntimeControl":
        state_dir = resolve_state_dir()
        profile_override = (
            os.environ.get("BOB_WHATSAPP_PROFILE", "").strip()
            or os.environ.get("WHATSAPP_PROFILE", "").strip()
        )
        profile_path = Path(profile_override).expanduser() if profile_override else (state_dir / "profile.json")
        if profile_path.exists():
            defaults = OwnerProfile.defaults()
            try:
                raw = json.loads(profile_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, ValueError) as exc:
                return cls(_fail_closed_profile(defaults, state_dir, warning=f"corrupt profile.json ({exc})"), state_dir)
            if not isinstance(raw, dict):
                return cls(_fail_closed_profile(defaults, state_dir, warning="profile.json must decode to a JSON object"), state_dir)

            raw_caps = raw.get("capabilities", {})
            if raw_caps is None:
                raw_caps = {}
            if not isinstance(raw_caps, dict):
                return cls(_fail_closed_profile(defaults, state_dir, warning="invalid capabilities block in profile.json"), state_dir)

            raw_allowed = raw.get("allowed_recipients", [])
            if raw_allowed is None:
                raw_allowed = []
            raw_blocked = raw.get("blocked_recipients", [])
            if raw_blocked is None:
                raw_blocked = []
            if not isinstance(raw_allowed, (list, tuple)) or not isinstance(raw_blocked, (list, tuple)):
                return cls(_fail_closed_profile(defaults, state_dir, warning="invalid recipient list in profile.json"), state_dir)

            raw_quiet = raw.get("quiet_hours")
            quiet_hours: tuple[str, str] | None = None
            if raw_quiet is not None:
                if (
                    not isinstance(raw_quiet, (list, tuple))
                    or len(raw_quiet) != 2
                    or not all(isinstance(part, str) for part in raw_quiet)
                ):
                    return cls(_fail_closed_profile(defaults, state_dir, warning="invalid quiet_hours in profile.json"), state_dir)
                try:
                    time.fromisoformat(raw_quiet[0])
                    time.fromisoformat(raw_quiet[1])
                except ValueError:
                    return cls(_fail_closed_profile(defaults, state_dir, warning="invalid quiet_hours timestamp in profile.json"), state_dir)
                quiet_hours = (raw_quiet[0], raw_quiet[1])

            raw_max_mutations = raw.get("max_external_mutations_per_day", 50)
            if raw_max_mutations is None:
                max_mutations = 50
            elif isinstance(raw_max_mutations, bool):
                return cls(_fail_closed_profile(defaults, state_dir, warning="invalid max_external_mutations_per_day in profile.json"), state_dir)
            else:
                try:
                    max_mutations = max(0, int(raw_max_mutations))
                except (TypeError, ValueError):
                    return cls(_fail_closed_profile(defaults, state_dir, warning="invalid max_external_mutations_per_day in profile.json"), state_dir)

            raw_messages_db = (
                os.environ.get("BOB_WHATSAPP_MESSAGES_DB", "").strip()
                or os.environ.get("WHATSAPP_MESSAGES_DB", "").strip()
                or str(raw.get("messages_db") or defaults.messages_db)
            )
            configured_url = str(raw.get("bridge_api_base_url") or defaults.bridge_api_base_url)
            raw_req_conf = raw.get("require_confirmation", True)
            raw_req_draft = raw.get("require_approved_draft_for_messages", True)
            min_interval = _parse_non_negative_int(
                os.environ.get("BOB_WHATSAPP_MIN_SEND_INTERVAL") or raw.get("min_seconds_between_external_sends", 0),
                0,
            )
            capabilities = {**defaults.capabilities, **{str(k): bool(v) for k, v in raw_caps.items() if isinstance(k, str)}}
            profile = OwnerProfile(
                profile_id=str(raw.get("profile_id") or defaults.profile_id),
                owner_name=str(raw.get("owner_name") or defaults.owner_name),
                messages_db=raw_messages_db,
                bridge_api_base_url=resolve_runtime_api_base_url(state_dir, configured_url),
                capabilities=capabilities,
                toolset=os.environ.get("BOB_WHATSAPP_TOOLSET", "").strip() or str(raw.get("toolset") or defaults.toolset),
                require_confirmation=True if raw_req_conf is None else bool(raw_req_conf),
                require_approved_draft_for_messages=True if raw_req_draft is None else bool(raw_req_draft),
                allowed_recipients=tuple(str(value) for value in raw_allowed),
                blocked_recipients=tuple(str(value) for value in raw_blocked),
                quiet_hours=quiet_hours,
                max_external_mutations_per_day=max_mutations,
                min_seconds_between_external_sends=min_interval,
            )
        else:
            defaults = OwnerProfile.defaults()
            profile = OwnerProfile(
                profile_id=defaults.profile_id,
                owner_name=defaults.owner_name,
                messages_db=defaults.messages_db,
                bridge_api_base_url=resolve_runtime_api_base_url(state_dir, defaults.bridge_api_base_url),
                capabilities=defaults.capabilities,
                toolset=defaults.toolset,
                min_seconds_between_external_sends=defaults.min_seconds_between_external_sends,
            )
        return cls(profile, state_dir)

    def initialize(self, *, overwrite: bool = False) -> Path:
        ensure_private_dir(self.state_dir)
        profile_path = self.state_dir / "profile.json"
        if not profile_path.exists() or overwrite:
            profile_path.write_text(
                json.dumps(asdict(self.profile), indent=2, ensure_ascii=False) + "\n",
                encoding="utf-8",
            )
            ensure_private_file(profile_path)
        token_path = self.state_dir / "bridge.token"
        if not token_path.exists() or overwrite:
            token_path.write_text(secrets.token_urlsafe(48) + "\n", encoding="utf-8")
            ensure_private_file(token_path)
        self._audit_key()
        self._ensure_audit_schema()
        return profile_path

    def authorize(
        self,
        *,
        tool: str,
        capability: Capability,
        confirmed: bool,
        subject: str = "",
        external: bool = False,
    ) -> tuple[bool, str]:
        enabled = bool(self.profile.capabilities.get(capability, False))
        if not enabled:
            reason = f"Capability {capability!r} is disabled for this owner profile"
            self.record(tool, capability, "denied", reason, subject)
            return False, reason
        if capability != "read" and self.profile.require_confirmation and not confirmed:
            reason = "Explicit confirmation is required"
            self.record(tool, capability, "confirmation_required", reason, subject)
            return False, reason
        if external:
            if subject in self.profile.blocked_recipients:
                reason = "Recipient is blocked by the owner policy"
                self.record(tool, capability, "denied", reason, subject)
                return False, reason
            if self.profile.allowed_recipients and subject not in self.profile.allowed_recipients:
                reason = "Recipient is not in the owner allowlist"
                self.record(tool, capability, "denied", reason, subject)
                return False, reason
            if self._in_quiet_hours():
                reason = "External mutations are disabled during quiet hours"
                self.record(tool, capability, "denied", reason, subject)
                return False, reason
            if self._external_mutations_today() >= self.profile.max_external_mutations_per_day:
                reason = "Daily external mutation limit reached"
                self.record(tool, capability, "denied", reason, subject)
                return False, reason
            cooldown = self._seconds_until_next_external_send()
            if cooldown > 0:
                reason = f"Anti-ban rate guard: wait {cooldown}s before the next outbound WhatsApp mutation"
                self.record(tool, capability, "denied", reason, subject)
                return False, reason
        self.record(tool, capability, "authorized", "Policy allowed the operation", subject)
        return True, "authorized"

    def record(
        self,
        tool: str,
        capability: Capability,
        decision: str,
        reason: str,
        subject: str = "",
    ) -> str:
        ensure_private_dir(self.state_dir)
        self._ensure_audit_schema()
        key = self._audit_key()
        with self._audit_connection() as connection:
            connection.execute("BEGIN IMMEDIATE")
            row = connection.execute(
                "SELECT event_hmac FROM audit_events ORDER BY sequence DESC LIMIT 1"
            ).fetchone()
            previous_hash = row[0] if row else ZERO_HASH
            event = {
                "timestamp": _utc_now(),
                "profile_id": self.profile.profile_id,
                "tool": tool,
                "capability": capability,
                "decision": decision,
                "reason": reason,
                "subject_hash": hashlib.sha256(subject.encode()).hexdigest() if subject else "",
                "previous_hash": previous_hash,
            }
            event_hmac = hmac.new(key, previous_hash.encode() + _canonical(event), hashlib.sha256).hexdigest()
            cur = connection.execute(
                "INSERT INTO audit_events(event_json, previous_hash, event_hmac) VALUES (?, ?, ?)",
                (json.dumps(event, sort_keys=True, ensure_ascii=False), previous_hash, event_hmac),
            )
            if cur.lastrowid and cur.lastrowid % 500 == 0:
                checkpoint_and_optimize_sqlite(connection)
        return event_hmac

    def verify_audit(self) -> tuple[bool, int, str]:
        self._ensure_audit_schema()
        key = self._audit_key()
        previous_hash = ZERO_HASH
        count = 0
        with self._audit_connection() as connection:
            rows = connection.execute(
                "SELECT sequence, event_json, previous_hash, event_hmac FROM audit_events ORDER BY sequence"
            )
            for sequence, event_json, stored_previous, event_hmac in rows:
                event = json.loads(event_json)
                if stored_previous != previous_hash or event.get("previous_hash") != previous_hash:
                    return False, count, f"broken previous_hash at sequence {sequence}"
                expected = hmac.new(key, previous_hash.encode() + _canonical(event), hashlib.sha256).hexdigest()
                if not hmac.compare_digest(event_hmac, expected):
                    return False, count, f"invalid event_hmac at sequence {sequence}"
                previous_hash = event_hmac
                count += 1
        return True, count, previous_hash

    def public_status(self) -> dict[str, Any]:
        valid, events, last_hash = self.verify_audit()
        return {
            "profile_id": self.profile.profile_id,
            "owner_name": self.profile.owner_name,
            "toolset": self.profile.toolset,
            "capabilities": self.profile.capabilities,
            "require_confirmation": self.profile.require_confirmation,
            "require_approved_draft_for_messages": self.profile.require_approved_draft_for_messages,
            "recipient_allowlist_enabled": bool(self.profile.allowed_recipients),
            "blocked_recipient_count": len(self.profile.blocked_recipients),
            "quiet_hours": self.profile.quiet_hours,
            "max_external_mutations_per_day": self.profile.max_external_mutations_per_day,
            "audit_valid": valid,
            "audit_events": events,
            "audit_head": last_hash,
        }

    @contextmanager
    def _audit_connection(self) -> Iterator[sqlite3.Connection]:
        with sqlite_connection(
            self.control_path,
            timeout=10,
            pragmas=("PRAGMA busy_timeout = 10000", "PRAGMA journal_mode = WAL"),
        ) as connection:
            yield connection

    def _ensure_audit_schema(self) -> None:
        ensure_private_dir(self.state_dir)
        with self._audit_connection() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS audit_events (
                    sequence INTEGER PRIMARY KEY AUTOINCREMENT,
                    event_json TEXT NOT NULL,
                    previous_hash TEXT NOT NULL,
                    event_hmac TEXT NOT NULL UNIQUE,
                    created_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP
                )"""
            )
            connection.execute(
                "CREATE INDEX IF NOT EXISTS idx_audit_events_created_at ON audit_events(created_at)"
            )
        ensure_private_file(self.control_path)

    def _audit_key(self) -> bytes:
        if not self.audit_key_path.exists():
            native_hex = ""
            if detect_secret_backend() != "private_file":
                try:
                    native_hex = load_native_secret(self.state_dir, "audit.key")
                except Exception:
                    native_hex = ""
            if native_hex:
                raw = native_hex.strip()
            else:
                value = secrets.token_hex(32) + "\n"
                try:
                    create_private_secret_file(self.audit_key_path, value)
                except FileExistsError:
                    pass
                raw = self.audit_key_path.read_text(encoding="utf-8").strip()
        else:
            raw = self.audit_key_path.read_text(encoding="utf-8").strip()
        try:
            key = bytes.fromhex(raw)
        except ValueError as error:
            raise RuntimeError("audit key is corrupt") from error
        if len(key) != 32:
            raise RuntimeError("audit key must contain exactly 32 bytes")
        return key

    def _in_quiet_hours(self) -> bool:
        if not self.profile.quiet_hours:
            return False
        try:
            start = time.fromisoformat(self.profile.quiet_hours[0])
            end = time.fromisoformat(self.profile.quiet_hours[1])
        except ValueError:
            return True
        now = datetime.now().astimezone().time().replace(tzinfo=None)
        return start <= now < end if start < end else now >= start or now < end

    def _external_mutations_today(self) -> int:
        today = datetime.now().astimezone().date()
        cutoff = (datetime.now(timezone.utc) - timedelta(days=2)).strftime("%Y-%m-%d %H:%M:%S")
        count = 0
        self._ensure_audit_schema()
        with self._audit_connection() as connection:
            for (event_json,) in connection.execute(
                "SELECT event_json FROM audit_events WHERE created_at >= ? ORDER BY sequence DESC",
                (cutoff,),
            ):
                event = json.loads(event_json)
                timestamp = datetime.fromisoformat(event["timestamp"]).astimezone()
                if (
                    timestamp.date() == today
                    and event.get("decision") == "authorized"
                    and event.get("capability") in {"write", "destructive"}
                    and event.get("tool") not in {"approve_message_draft", "create_message_draft"}
                ):
                    count += 1
        return count

    def _seconds_until_next_external_send(self) -> int:
        min_gap = self.profile.min_seconds_between_external_sends
        if min_gap <= 0:
            return 0
        self._ensure_audit_schema()
        now = datetime.now(timezone.utc)
        cutoff = (now - timedelta(seconds=min_gap + 3600)).strftime("%Y-%m-%d %H:%M:%S")
        with self._audit_connection() as connection:
            rows = connection.execute(
                "SELECT event_json FROM audit_events WHERE created_at >= ? ORDER BY sequence DESC",
                (cutoff,),
            ).fetchall()
        for (event_json,) in rows:
            event = json.loads(event_json)
            if (
                event.get("decision") == "authorized"
                and event.get("capability") in {"write", "destructive"}
                and event.get("tool") not in {"approve_message_draft", "create_message_draft", "download_media"}
            ):
                last_at = datetime.fromisoformat(event["timestamp"]).astimezone(timezone.utc)
                elapsed = (now - last_at).total_seconds()
                if elapsed < min_gap:
                    return max(1, int(min_gap - elapsed + 0.999))
                return 0
        return 0


class DraftStore:
    """Local review queue plus durable at-most-once outbound state machine."""

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with sqlite_connection(
            self.path,
            timeout=10,
            row_factory=sqlite3.Row,
            pragmas=("PRAGMA busy_timeout = 10000", "PRAGMA journal_mode = WAL"),
        ) as connection:
            yield connection

    def __init__(self, state_dir: Path):
        ensure_private_dir(state_dir)
        self.path = state_dir / "control.db"
        with self._connect() as connection:
            connection.execute(
                """CREATE TABLE IF NOT EXISTS message_drafts (
                    id TEXT PRIMARY KEY,
                    recipient TEXT NOT NULL,
                    message TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('draft','approved','consumed','cancelled')),
                    created_at TEXT NOT NULL,
                    approved_at TEXT,
                    consumed_at TEXT
                )"""
            )
            connection.execute(
                """CREATE TABLE IF NOT EXISTS outbound_messages (
                    idempotency_key TEXT PRIMARY KEY,
                    draft_id TEXT NOT NULL UNIQUE,
                    recipient TEXT NOT NULL,
                    message_sha256 TEXT NOT NULL,
                    status TEXT NOT NULL CHECK(status IN ('queued','sending','sent','failed','ambiguous')),
                    attempts INTEGER NOT NULL DEFAULT 0,
                    last_error TEXT,
                    whatsapp_message_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY(draft_id) REFERENCES message_drafts(id)
                )"""
            )
            columns = {row[1] for row in connection.execute("PRAGMA table_info(outbound_messages)")}
            if "whatsapp_message_id" not in columns:
                connection.execute("ALTER TABLE outbound_messages ADD COLUMN whatsapp_message_id TEXT")
        ensure_private_file(self.path)

    def create(self, recipient: str, message: str) -> dict[str, Any]:
        if not recipient.strip() or not message.strip():
            raise ValueError("recipient and message must be non-empty")
        draft_id = str(uuid.uuid4())
        created_at = _utc_now()
        with self._connect() as connection:
            connection.execute(
                "INSERT INTO message_drafts(id, recipient, message, status, created_at) VALUES (?, ?, ?, 'draft', ?)",
                (draft_id, recipient.strip(), message, created_at),
            )
        return self.get(draft_id)

    def get(self, draft_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            row = connection.execute(
                "SELECT * FROM message_drafts WHERE id = ?", (draft_id,)
            ).fetchone()
        if row is None:
            raise KeyError("draft not found")
        return dict(row)

    def list(self, status: str = "") -> list[dict[str, Any]]:
        with self._connect() as connection:
            if status:
                rows = connection.execute(
                    "SELECT * FROM message_drafts WHERE status = ? ORDER BY created_at DESC", (status,)
                ).fetchall()
            else:
                rows = connection.execute(
                    "SELECT * FROM message_drafts ORDER BY created_at DESC"
                ).fetchall()
        return [dict(row) for row in rows]

    def approve(self, draft_id: str) -> dict[str, Any]:
        with self._connect() as connection:
            changed = connection.execute(
                "UPDATE message_drafts SET status = 'approved', approved_at = ? WHERE id = ? AND status = 'draft'",
                (_utc_now(), draft_id),
            ).rowcount
        if changed != 1:
            raise ValueError("draft must exist and be in draft status")
        return self.get(draft_id)

    def prepare_delivery(self, draft_id: str, recipient: str, message: str) -> dict[str, Any]:
        """Atomically consume one exact approved draft and create its durable outbox row."""
        now = _utc_now()
        digest = hashlib.sha256(message.encode()).hexdigest()
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            existing = connection.execute(
                "SELECT * FROM outbound_messages WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            if existing is not None:
                if existing["recipient"] != recipient or existing["message_sha256"] != digest:
                    raise ValueError("recipient and message do not match the existing delivery")
                return dict(existing)
            draft = connection.execute(
                "SELECT * FROM message_drafts WHERE id = ?", (draft_id,)
            ).fetchone()
            if draft is None:
                raise KeyError("draft not found")
            if draft["status"] != "approved":
                raise ValueError("draft is not approved")
            if draft["recipient"] != recipient or draft["message"] != message:
                raise ValueError("recipient and message must exactly match the approved draft")
            changed = connection.execute(
                "UPDATE message_drafts SET status = 'consumed', consumed_at = ? WHERE id = ? AND status = 'approved'",
                (now, draft_id),
            ).rowcount
            if changed != 1:
                raise ValueError("approved draft was already consumed")
            connection.execute(
                """INSERT INTO outbound_messages
                (idempotency_key, draft_id, recipient, message_sha256, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, 'queued', ?, ?)""",
                (draft_id, draft_id, recipient, digest, now, now),
            )
            row = connection.execute(
                "SELECT * FROM outbound_messages WHERE draft_id = ?", (draft_id,)
            ).fetchone()
            return dict(row)

    def begin_delivery(self, idempotency_key: str) -> dict[str, Any]:
        with self._connect() as connection:
            changed = connection.execute(
                """UPDATE outbound_messages
                SET status = 'sending', attempts = attempts + 1, updated_at = ?, last_error = NULL
                WHERE idempotency_key = ? AND status IN ('queued', 'failed')""",
                (_utc_now(), idempotency_key),
            ).rowcount
            if changed != 1:
                row = connection.execute(
                    "SELECT status FROM outbound_messages WHERE idempotency_key = ?", (idempotency_key,)
                ).fetchone()
                status = row["status"] if row else "missing"
                raise ValueError(f"delivery cannot start from status {status}")
            row = connection.execute(
                "SELECT * FROM outbound_messages WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            return dict(row)

    def finish_delivery(
        self, idempotency_key: str, status: str, error: str = "", whatsapp_message_id: str = ""
    ) -> dict[str, Any]:
        if status not in {"sent", "failed", "ambiguous"}:
            raise ValueError("invalid terminal delivery status")
        with self._connect() as connection:
            changed = connection.execute(
                """UPDATE outbound_messages
                SET status = ?, last_error = ?, whatsapp_message_id = ?, updated_at = ?
                WHERE idempotency_key = ? AND status = 'sending'""",
                (status, error[:1000], whatsapp_message_id or None, _utc_now(), idempotency_key),
            ).rowcount
            if changed != 1:
                raise ValueError("delivery is not in sending status")
            row = connection.execute(
                "SELECT * FROM outbound_messages WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            return dict(row)

    def reconcile_sent(self, idempotency_key: str, whatsapp_message_id: str) -> dict[str, Any]:
        """Promote an ambiguous in-flight delivery using independently observed bridge evidence."""
        if not idempotency_key or not whatsapp_message_id:
            raise ValueError("idempotency key and WhatsApp message ID are required")
        with self._connect() as connection:
            changed = connection.execute(
                """UPDATE outbound_messages
                SET status = 'sent', last_error = '', whatsapp_message_id = ?, updated_at = ?
                WHERE idempotency_key = ? AND status IN ('sending', 'ambiguous')""",
                (whatsapp_message_id, _utc_now(), idempotency_key),
            ).rowcount
            if changed != 1:
                raise ValueError("delivery is not awaiting reconciliation")
            row = connection.execute(
                "SELECT * FROM outbound_messages WHERE idempotency_key = ?", (idempotency_key,)
            ).fetchone()
            return dict(row)
