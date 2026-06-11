from __future__ import annotations

import json
import sqlite3

from .schemas import IngestionDecision, SourceRecord


REGISTRY_STATUSES = {"new", "unchanged", "updated", "quarantined", "failed"}


def init_registry(conn: sqlite3.Connection) -> None:
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS ingestion_sources (
          source_id TEXT PRIMARY KEY,
          client_id TEXT NOT NULL,
          scope TEXT NOT NULL,
          source_type TEXT NOT NULL,
          uri TEXT NOT NULL,
          title TEXT,
          source_hash TEXT NOT NULL,
          content_length INTEGER NOT NULL,
          extractor_version TEXT NOT NULL,
          retrieved_at TEXT NOT NULL,
          last_ingested_at TEXT NOT NULL,
          status TEXT NOT NULL,
          quarantined INTEGER DEFAULT 0,
          risk_flags JSON,
          metadata JSON
        )
        """
    )
    conn.execute(
        """
        CREATE UNIQUE INDEX IF NOT EXISTS idx_ingestion_sources_identity
        ON ingestion_sources(client_id, scope, uri, extractor_version)
        """
    )
    conn.commit()


def register_ingestion(conn: sqlite3.Connection, source: SourceRecord) -> IngestionDecision:
    init_registry(conn)
    existing = conn.execute(
        """
        SELECT source_id, source_hash, status, quarantined
        FROM ingestion_sources
        WHERE client_id = ?
          AND scope = ?
          AND uri = ?
          AND extractor_version = ?
        LIMIT 1
        """,
        (source.client_id, source.scope, source.uri, source.extractor_version),
    ).fetchone()

    if source.quarantined:
        _upsert_source(conn, source, "quarantined")
        return IngestionDecision(
            action="write_warning",
            reason="Source quarantined; skipping raw chunk write",
            status="quarantined",
        )

    if existing:
        existing_hash = existing["source_hash"] if isinstance(existing, sqlite3.Row) else existing[1]
        existing_status = existing["status"] if isinstance(existing, sqlite3.Row) else existing[2]
        if existing_hash == source.source_hash and existing_status == "failed":
            _upsert_source(conn, source, "updated")
            return IngestionDecision(
                action="write_chunks",
                reason="Previous ingestion failed; retrying unchanged source hash",
                status="updated",
            )
        if existing_hash == source.source_hash:
            _upsert_source(conn, source, "unchanged")
            return IngestionDecision(action="skip", reason="Unchanged source hash", status="unchanged")
        _upsert_source(conn, source, "updated")
        return IngestionDecision(action="write_chunks", reason="Source hash changed", status="updated")

    _upsert_source(conn, source, "new")
    return IngestionDecision(action="write_chunks", reason="New source", status="new")


def mark_ingestion_failed(conn: sqlite3.Connection, source: SourceRecord, reason: str) -> IngestionDecision:
    metadata = dict(source.metadata)
    metadata["failure_reason"] = reason
    failed_source = SourceRecord(
        source_id=source.source_id,
        client_id=source.client_id,
        scope=source.scope,
        source_type=source.source_type,
        uri=source.uri,
        title=source.title,
        source_hash=source.source_hash,
        content_length=source.content_length,
        retrieved_at=source.retrieved_at,
        last_ingested_at=source.last_ingested_at,
        extractor_version=source.extractor_version,
        status="failed",
        quarantined=source.quarantined,
        risk_flags=source.risk_flags,
        metadata=metadata,
        created_at=source.created_at,
    )
    _upsert_source(conn, failed_source, "failed")
    return IngestionDecision(action="fail", reason=reason, status="failed")


def _upsert_source(conn: sqlite3.Connection, source: SourceRecord, status: str) -> None:
    if status not in REGISTRY_STATUSES:
        raise ValueError(f"invalid ingestion source status: {status}")

    conn.execute(
        """
        INSERT INTO ingestion_sources (
          source_id, client_id, scope, source_type, uri, title, source_hash,
          content_length, extractor_version, retrieved_at, last_ingested_at,
          status, quarantined, risk_flags, metadata
        )
        VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        ON CONFLICT(client_id, scope, uri, extractor_version) DO UPDATE SET
          source_id = excluded.source_id,
          source_type = excluded.source_type,
          title = excluded.title,
          source_hash = excluded.source_hash,
          content_length = excluded.content_length,
          retrieved_at = excluded.retrieved_at,
          last_ingested_at = excluded.last_ingested_at,
          status = excluded.status,
          quarantined = excluded.quarantined,
          risk_flags = excluded.risk_flags,
          metadata = excluded.metadata
        """,
        (
            source.source_id,
            source.client_id,
            source.scope,
            source.source_type,
            source.uri,
            source.title,
            source.source_hash,
            source.content_length,
            source.extractor_version,
            source.retrieved_at,
            source.last_ingested_at,
            status,
            int(source.quarantined),
            json.dumps(list(source.risk_flags), ensure_ascii=False),
            json.dumps(source.metadata, ensure_ascii=False),
        ),
    )
    conn.commit()
