"""Enterprise ingestion pipeline scaffold."""

from .pipeline import build_memory_payload, ingest_source, write_ingestion_to_memory
from .registry import init_registry, mark_ingestion_failed, register_ingestion
from .schemas import ChunkRecord, IngestionDecision, IngestionResult, SourceInput, SourceRecord

__all__ = [
    "ChunkRecord",
    "IngestionResult",
    "IngestionDecision",
    "SourceInput",
    "SourceRecord",
    "build_memory_payload",
    "ingest_source",
    "init_registry",
    "mark_ingestion_failed",
    "register_ingestion",
    "write_ingestion_to_memory",
]
