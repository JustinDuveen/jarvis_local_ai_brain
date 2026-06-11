from __future__ import annotations

import hashlib
from dataclasses import asdict
from typing import Any

from .chunking import clean_source_text, estimate_tokens, split_chunk_sections
from .registry import mark_ingestion_failed, register_ingestion
from .schemas import ChunkRecord, IngestionResult, SourceInput, SourceRecord, utc_now
from .security import assess_untrusted_text


SOURCE_SYSTEM = "enterprise_ingestion_pipeline"
EXTRACTOR_VERSION = "enterprise-ingestion-v0.2"


def stable_hash(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def ingest_source(source: SourceInput, *, max_chunk_chars: int = 1800) -> IngestionResult:
    source.validate()
    cleaned_text = clean_source_text(source.content, source.source_type)
    assessment = assess_untrusted_text(cleaned_text)
    source_hash = stable_hash("|".join([source.client_id, source.scope, source.uri, assessment.text]))
    source_id = f"ing-src-{stable_hash('|'.join([source.client_id, source.scope, source.uri, EXTRACTOR_VERSION]))[:16]}"
    retrieved_at = utc_now()

    source_record = SourceRecord(
        source_id=source_id,
        client_id=source.client_id,
        scope=source.scope,
        source_type=source.source_type,
        uri=source.uri,
        title=source.title or source.uri,
        source_hash=source_hash,
        content_length=len(assessment.text),
        retrieved_at=retrieved_at,
        last_ingested_at=retrieved_at,
        extractor_version=EXTRACTOR_VERSION,
        status="pending",
        quarantined=assessment.quarantined,
        risk_flags=assessment.risk_flags,
        metadata=dict(source.metadata),
        created_at=retrieved_at,
    )

    chunks = []
    for index, chunk in enumerate(split_chunk_sections(assessment.text, max_chunk_chars)):
        chunk_hash = stable_hash("|".join([source_id, str(index), chunk.section_path, chunk.text]))
        chunks.append(
            ChunkRecord(
                chunk_id=f"ing-chunk-{chunk_hash[:16]}",
                source_id=source_id,
                source_hash=source_hash,
                client_id=source.client_id,
                scope=source.scope,
                chunk_index=index,
                chunk_text=chunk.text,
                chunk_hash=chunk_hash,
                chunk_type="text",
                section_path=chunk.section_path,
                token_estimate=estimate_tokens(chunk.text),
                retrieved_at=retrieved_at,
                extractor_version=EXTRACTOR_VERSION,
                quarantined=assessment.quarantined,
                risk_flags=assessment.risk_flags,
                citation={"uri": source.uri, "title": source_record.title},
                metadata=dict(source.metadata),
            )
        )

    warnings = assessment.risk_flags
    return IngestionResult(source=source_record, chunks=tuple(chunks), warnings=warnings)


def build_memory_payload(result: IngestionResult, *, allow_quarantined: bool = False) -> dict[str, Any]:
    source = result.source
    event = {
        "content": f"Ingested source: {source.title}",
        "source": SOURCE_SYSTEM,
        "event_type": "ingestion_source",
        "metadata": {
            "scope": source.scope,
            "source_system": SOURCE_SYSTEM,
            "entity_id": source.source_id,
            "client_id": source.client_id,
            "source_uri": source.uri,
            "source_hash": source.source_hash,
            "retrieved_at": source.retrieved_at,
            "extractor_version": source.extractor_version,
            "quarantined": source.quarantined,
            "risk_flags": list(source.risk_flags),
        },
        "confidence": 80 if not source.quarantined else 60,
        "importance": 60,
    }

    facts = []
    for chunk in result.chunks:
        if chunk.quarantined and not allow_quarantined:
            continue
        facts.append(_chunk_fact(chunk))

    if source.quarantined and not allow_quarantined:
        facts.append(_warning_fact(source))

    return {"event": event, "facts": facts, "links": []}


def write_ingestion_to_memory(brain: Any, result: IngestionResult, *, allow_quarantined: bool = False) -> dict[str, Any]:
    if hasattr(brain, "conn"):
        decision = register_ingestion(brain.conn, result.source)
        if decision.action == "skip":
            return {
                "status": "skipped",
                "reason": decision.reason,
                "decision": decision.action,
                "registry_status": decision.status,
                "fact_results": [],
            }
        if decision.action == "fail":
            return {
                "status": "error",
                "reason": decision.reason,
                "decision": decision.action,
                "registry_status": decision.status,
                "fact_results": [],
            }

    payload = build_memory_payload(result, allow_quarantined=allow_quarantined)
    if not payload["facts"]:
        return {"status": "skipped", "reason": "no_safe_facts", "fact_results": []}
    write_result = brain.write(payload)
    if hasattr(brain, "conn") and write_result.get("status") != "success":
        failed = mark_ingestion_failed(brain.conn, result.source, str(write_result.get("message") or write_result.get("reason") or "memory write failed"))
        write_result.setdefault("decision", failed.action)
        write_result.setdefault("registry_status", failed.status)
    return write_result


def _chunk_fact(chunk: ChunkRecord) -> dict[str, Any]:
    return {
        "key": f"ingestion.chunk.{chunk.chunk_id}",
        "class": "research_finding",
        "value": {
            "source_id": chunk.source_id,
            "chunk_id": chunk.chunk_id,
            "text": chunk.chunk_text,
            "section_path": chunk.section_path,
            "citation": chunk.citation,
        },
        "confidence": 70,
        "importance": 60,
        "metadata": {
            "scope": chunk.scope,
            "entity_id": chunk.source_id,
            "source_system": SOURCE_SYSTEM,
            "client_id": chunk.client_id,
            "source_hash": chunk.source_hash,
            "chunk_hash": chunk.chunk_hash,
            "section_path": chunk.section_path,
            "retrieved_at": chunk.retrieved_at,
            "extractor_version": chunk.extractor_version,
            "helpful_for": ["retrieval", "ingestion"],
            "tags": ["ingested_chunk"],
            "decay": "medium",
        },
    }


def _warning_fact(source: SourceRecord) -> dict[str, Any]:
    return {
        "key": f"ingestion.warning.{source.source_id}",
        "class": "warning",
        "value": {
            "source_id": source.source_id,
            "uri": source.uri,
            "title": source.title,
            "risk_flags": list(source.risk_flags),
            "message": "Source was quarantined; untrusted content was not written to canonical memory.",
        },
        "confidence": 95,
        "importance": 80,
        "metadata": {
            "scope": source.scope,
            "entity_id": source.source_id,
            "source_system": SOURCE_SYSTEM,
            "client_id": source.client_id,
            "source_hash": source.source_hash,
            "retrieved_at": source.retrieved_at,
            "extractor_version": source.extractor_version,
            "helpful_for": ["security", "ingestion_review"],
            "tags": ["quarantine", "ingestion"],
            "decay": "medium",
        },
    }


def result_as_dict(result: IngestionResult) -> dict[str, Any]:
    return asdict(result)
