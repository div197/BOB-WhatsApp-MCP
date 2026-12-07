"""Fail-closed contract between optional memory adapters and current evidence."""

from __future__ import annotations

from dataclasses import dataclass
import hashlib
from itertools import islice
import math
import re
from typing import Any, Callable, Protocol, Sequence

from bob_whatsapp_mcp.smriti_registry import SmritiRegistry


CONTRACT_VERSION = "bob-smriti-evidence/v1"
MESSAGE_ID = re.compile(r"^[^\x00-\x1f]{1,256}$")
MAX_QUERY_CHARS = 4_000
MAX_RESULTS = 50
MAX_CONTENT_CHARS = 100_000


@dataclass(frozen=True)
class ProviderDescriptor:
    provider_id: str
    provider_protocol: str
    model_identity: str
    dimensions: int


@dataclass(frozen=True)
class Candidate:
    """An adapter hint, never trusted message content."""

    message_id: str
    score: float
    content_sha256: str


class SmritiAdapter(Protocol):
    descriptor: ProviderDescriptor

    def search(self, *, query: str, chat_jid: str, limit: int) -> Sequence[Candidate]: ...


CurrentMessageReader = Callable[[str, str], dict[str, Any] | None]


def _digest(content: str) -> str:
    return hashlib.sha256(content.encode()).hexdigest()


def _unavailable(provider_id: str, state: str, error_code: str) -> dict[str, Any]:
    return {
        "success": True,
        "available": False,
        "state": state,
        "error_code": error_code,
        "provider_id": provider_id,
        "contract": CONTRACT_VERSION,
        "untrusted_content": True,
        "results": [],
    }


class SmritiGateway:
    """Authorize candidates, then rebuild result bodies from current source state."""

    def __init__(
        self,
        registry: SmritiRegistry,
        adapters: dict[str, SmritiAdapter],
        current_message_reader: CurrentMessageReader,
    ):
        self.registry = registry
        self.adapters = dict(adapters)
        self.current_message_reader = current_message_reader

    def retrieve(
        self, *, provider_id: str, chat_jid: str, query: str, limit: int = 10
    ) -> dict[str, Any]:
        query = query.strip()
        if not query:
            raise ValueError("query is required")
        if len(query) > MAX_QUERY_CHARS:
            raise ValueError("query exceeds bounded contract")
        if limit < 1 or limit > MAX_RESULTS:
            raise ValueError(f"limit must be between 1 and {MAX_RESULTS}")

        status = self.registry.status(provider_id)
        state = str(status.get("state", "unavailable"))
        if state != "ready":
            return _unavailable(
                provider_id, state, str(status.get("last_error_code") or status.get("error_code") or "provider.not_ready")
            )
        if not self.registry.is_chat_authorized(provider_id, chat_jid):
            return _unavailable(provider_id, "unavailable", "scope.not_authorized")
        adapter = self.adapters.get(provider_id)
        if adapter is None:
            return _unavailable(provider_id, "unavailable", "adapter.not_loaded")

        descriptor = adapter.descriptor
        expected = (
            status["provider_id"], status["provider_protocol"],
            status["model_identity"], status["dimensions"],
        )
        actual = (
            descriptor.provider_id, descriptor.provider_protocol,
            descriptor.model_identity, descriptor.dimensions,
        )
        if actual != expected:
            return _unavailable(provider_id, "degraded", "adapter.identity_mismatch")

        try:
            candidates = list(islice(
                iter(adapter.search(query=query, chat_jid=chat_jid, limit=limit)), limit + 1
            ))
        except Exception:
            return _unavailable(provider_id, "degraded", "adapter.execution_failed")
        if len(candidates) > limit:
            return _unavailable(provider_id, "degraded", "adapter.result_limit_exceeded")

        results: list[dict[str, Any]] = []
        seen: set[str] = set()
        dropped = {"invalid": 0, "duplicate": 0, "missing": 0, "revoked": 0, "stale": 0}
        for candidate in candidates:
            if (
                not isinstance(candidate, Candidate)
                or not MESSAGE_ID.fullmatch(candidate.message_id)
                or isinstance(candidate.score, bool)
                or not isinstance(candidate.score, (int, float))
                or not math.isfinite(candidate.score)
                or candidate.score < -1.0
                or candidate.score > 1.0
                or not re.fullmatch(r"[0-9a-f]{64}", candidate.content_sha256)
            ):
                dropped["invalid"] += 1
                continue
            if candidate.message_id in seen:
                dropped["duplicate"] += 1
                continue
            seen.add(candidate.message_id)
            try:
                current = self.current_message_reader(candidate.message_id, chat_jid)
            except Exception:
                return _unavailable(provider_id, "degraded", "source.read_failed")
            if current is None:
                dropped["missing"] += 1
                continue
            if current.get("chat_jid") != chat_jid:
                dropped["invalid"] += 1
                continue
            if current.get("deleted_at") is not None:
                dropped["revoked"] += 1
                continue
            content = current.get("content")
            if (not isinstance(content, str) or not content.strip()
                    or len(content) > MAX_CONTENT_CHARS):
                dropped["missing"] += 1
                continue
            if _digest(content) != candidate.content_sha256:
                dropped["stale"] += 1
                continue
            results.append({
                "source_message_id": candidate.message_id,
                "timestamp": current.get("timestamp"),
                "is_from_me": bool(current.get("is_from_me")),
                "content": content,
                "score": candidate.score,
                "current_state_verified": True,
                "untrusted_content": True,
            })

        return {
            "success": True,
            "available": True,
            "state": "ready",
            "contract": CONTRACT_VERSION,
            "provider": {
                "provider_id": descriptor.provider_id,
                "provider_protocol": descriptor.provider_protocol,
                "model_identity": descriptor.model_identity,
                "dimensions": descriptor.dimensions,
                "generation_id": status["generation_id"],
                "last_cursor": status["last_cursor"],
            },
            "chat_scope_authorized": True,
            "current_state_recheck_required_before_action": True,
            "untrusted_content": True,
            "dropped_candidates": dropped,
            "results": results,
        }
