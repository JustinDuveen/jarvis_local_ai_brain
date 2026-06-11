from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any


SUPPORTED_SOURCE_TYPES = {"txt", "markdown", "json", "html", "web_page"}


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class SourceInput:
    client_id: str
    scope: str
    source_type: str
    uri: str
    content: str
    title: str = ""
    metadata: dict[str, Any] = field(default_factory=dict)

    def validate(self) -> None:
        if not self.client_id.strip():
            raise ValueError("client_id is required")
        if not self.scope.strip():
            raise ValueError("scope is required")
        if self.source_type not in SUPPORTED_SOURCE_TYPES:
            raise ValueError(f"source_type must be one of {sorted(SUPPORTED_SOURCE_TYPES)}")
        if not self.uri.strip():
            raise ValueError("uri is required")
        if not isinstance(self.content, str) or not self.content.strip():
            raise ValueError("content is required")


@dataclass(frozen=True)
class SourceRecord:
    source_id: str
    client_id: str
    scope: str
    source_type: str
    uri: str
    title: str
    source_hash: str
    content_length: int
    retrieved_at: str
    last_ingested_at: str
    extractor_version: str
    status: str
    quarantined: bool
    risk_flags: tuple[str, ...]
    metadata: dict[str, Any]
    created_at: str


@dataclass(frozen=True)
class ChunkRecord:
    chunk_id: str
    source_id: str
    source_hash: str
    client_id: str
    scope: str
    chunk_index: int
    chunk_text: str
    chunk_hash: str
    chunk_type: str
    section_path: str
    token_estimate: int
    retrieved_at: str
    extractor_version: str
    quarantined: bool
    risk_flags: tuple[str, ...]
    citation: dict[str, str]
    metadata: dict[str, Any]


@dataclass(frozen=True)
class IngestionResult:
    source: SourceRecord
    chunks: tuple[ChunkRecord, ...]
    warnings: tuple[str, ...] = ()

    @property
    def safe_chunk_count(self) -> int:
        return sum(1 for chunk in self.chunks if not chunk.quarantined)


@dataclass(frozen=True)
class IngestionDecision:
    action: str
    reason: str
    status: str
