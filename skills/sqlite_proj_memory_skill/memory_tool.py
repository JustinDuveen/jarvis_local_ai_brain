#!/usr/bin/env python3
"""
Codex Desktop SQLite Memory Tool (V1)
Event-first memory with FTS5, graph links, JSON metadata, and policy enforcement.
Usage:
  python memory_tool.py init
  python memory_tool.py write '{"event": {...}, "facts": [...], "links": [...]}'
  echo '{"event": {...}, "facts": [...]}' | python memory_tool.py write -
  python memory_tool.py write @payload.json
  python memory_tool.py read '{"key": "...", "query": "...", "class": "...", "helpful_for": "...", "limit": 10}'
  echo '{"class": "product_fact", "limit": 10}' | python memory_tool.py read -
  python memory_tool.py graph '{"entity_id": "...", "depth": 1}'
  python memory_tool.py cleanup
  python memory_tool.py rebuild_vectors '{"limit": 500}'
"""

import sqlite3
import json
import sys
import uuid
import re
import hashlib
import os
from array import array
from pathlib import Path
from datetime import datetime, timezone
from typing import Dict, List, Any, Optional, Tuple

try:
    import numpy as np
    if not hasattr(np, "zeros") or not hasattr(np, "asarray"):
        np = None
except Exception:  # pragma: no cover - optional vector acceleration
    np = None

# ---------------------------------------------------------
# CONFIG & POLICY MAPPINGS
# ---------------------------------------------------------
PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_DB_PATH = PROJECT_ROOT / "memory_sqlite_db" / "replyready-memory.db"
PROJECT_AI_DEPS = PROJECT_ROOT / "vendor_ai_deps"
if PROJECT_AI_DEPS.exists():
    sys.path.insert(0, str(PROJECT_AI_DEPS))

DECAY_MAP = {"fast": 30, "medium": 90, "slow": 365, "none": 999999}
SCHEMA_VERSION = 2
HASH_VECTOR_MODEL = "hash-vec-v1"
SEMANTIC_VECTOR_MODEL = "all-MiniLM-L6-v2"
VECTOR_MODEL = HASH_VECTOR_MODEL
VECTOR_DIMENSIONS = 384
VECTOR_BACKEND_ENV = "MEMORY_VECTOR_BACKEND"
VECTOR_MODEL_ENV = "MEMORY_EMBEDDING_MODEL"
VECTOR_CACHE_ENV = "MEMORY_EMBEDDING_CACHE_DIR"
VECTOR_BACKEND_AUTO = "auto"
VECTOR_BACKEND_HASH = "hash"
VECTOR_BACKEND_SQLITE_VEC = "sqlite_vec"
SQLITE_VEC_INDEX_TABLE = "memory_vec_index"
RRF_K = 60.0
RRF_SCALE = 100.0
HIGH_CONFIDENCE_THRESHOLD = 80
CONFLICT_STATUS_OPEN = "open"
CONFLICT_STATUS_RESOLVED = "resolved"
CONFLICT_TYPE_CONTRADICTS = "contradicts"
CONFLICT_TYPE_SUPERSEDES = "supersedes"
VALID_CLASSES = {
    "user_preference", "business_fact", "product_fact", "technical_decision",
    "workflow_rule", "pricing_fact", "customer_insight", "sales_strategy",
    "research_finding", "task_state", "warning", "constraint", "reusable_prompt"
}
VALID_RELATIONS = {
    "related_to", "depends_on", "helpful_for", "contradicts", "supersedes",
    "derived_from", "belongs_to", "blocks", "enables", "example_of"
}

class MemoryBrain:
    _sentence_transformer_model = None
    _sentence_transformer_model_name = ""

    def __init__(self, db_path: Optional[str] = None):
        self.db_path = str(db_path or os.getenv("REPLYREADY_MEMORY_DB_PATH", DEFAULT_DB_PATH))
        self.vector_backend = self._requested_vector_backend()
        self.semantic_model_name = os.getenv(VECTOR_MODEL_ENV, SEMANTIC_VECTOR_MODEL).strip() or SEMANTIC_VECTOR_MODEL
        self.sqlite_vec_available = False
        self.sqlite_vec_error = ""
        self.embedding_error = ""
        self.conn = self._connect()
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(self.db_path)
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA cache_size=-64000")  # 64MB cache
        conn.row_factory = sqlite3.Row
        self.sqlite_vec_available = self._load_sqlite_vec(conn)
        return conn

    def _requested_vector_backend(self) -> str:
        backend = os.getenv(VECTOR_BACKEND_ENV, VECTOR_BACKEND_AUTO).strip().lower()
        if backend in {"sqlite-vec", "sqlitevec", "vec"}:
            return VECTOR_BACKEND_SQLITE_VEC
        if backend in {VECTOR_BACKEND_AUTO, VECTOR_BACKEND_HASH, VECTOR_BACKEND_SQLITE_VEC}:
            return backend
        return VECTOR_BACKEND_AUTO

    def _load_sqlite_vec(self, conn: sqlite3.Connection) -> bool:
        if self.vector_backend == VECTOR_BACKEND_HASH:
            return False

        try:
            import sqlite_vec  # type: ignore

            conn.enable_load_extension(True)
            sqlite_vec.load(conn)
            conn.enable_load_extension(False)
            return True
        except Exception as exc:
            self.sqlite_vec_error = str(exc)
            try:
                conn.enable_load_extension(False)
            except Exception:
                pass
            if self.vector_backend == VECTOR_BACKEND_SQLITE_VEC:
                raise RuntimeError(f"sqlite-vec backend requested but unavailable: {exc}") from exc
            return False

    def _ensure_sqlite_vec_schema(self) -> None:
        if not self.sqlite_vec_available:
            return

        self.conn.execute(
            f"""
            CREATE VIRTUAL TABLE IF NOT EXISTS {SQLITE_VEC_INDEX_TABLE}
            USING vec0(
              fact_id TEXT,
              fact_embedding float[{VECTOR_DIMENSIONS}] distance_metric=cosine
            )
            """
        )

    def _init_schema(self):
        schema = """
        CREATE TABLE IF NOT EXISTS memory_events (
          id TEXT PRIMARY KEY, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          source TEXT, event_type TEXT, content TEXT NOT NULL, metadata JSON,
          importance INTEGER DEFAULT 50, confidence INTEGER DEFAULT 70,
          ttl_days INTEGER, archived INTEGER DEFAULT 0
        );
        CREATE TABLE IF NOT EXISTS memory_facts (
          id TEXT PRIMARY KEY, event_id TEXT, key TEXT NOT NULL, value JSON NOT NULL,
          class TEXT, created_at TEXT NOT NULL, updated_at TEXT NOT NULL,
          confidence INTEGER DEFAULT 70, importance INTEGER DEFAULT 50,
          metadata JSON, FOREIGN KEY(event_id) REFERENCES memory_events(id)
        );
        CREATE TABLE IF NOT EXISTS memory_links (
          id TEXT PRIMARY KEY, from_id TEXT NOT NULL, to_id TEXT NOT NULL,
          relation TEXT NOT NULL, strength INTEGER DEFAULT 50,
          created_at TEXT NOT NULL, metadata JSON
        );
        CREATE TABLE IF NOT EXISTS memory_vectors (
          fact_id TEXT PRIMARY KEY,
          embedding BLOB NOT NULL,
          model TEXT NOT NULL,
          dimensions INTEGER NOT NULL,
          content_hash TEXT NOT NULL,
          created_at TEXT NOT NULL,
          updated_at TEXT NOT NULL,
          archived INTEGER DEFAULT 0,
          FOREIGN KEY(fact_id) REFERENCES memory_facts(id) ON DELETE CASCADE
        );
        CREATE TABLE IF NOT EXISTS memory_fact_versions (
          id TEXT PRIMARY KEY,
          fact_id TEXT NOT NULL,
          version_number INTEGER NOT NULL,
          event_id TEXT,
          value JSON NOT NULL,
          metadata JSON,
          confidence INTEGER DEFAULT 70,
          importance INTEGER DEFAULT 50,
          change_type TEXT NOT NULL,
          created_at TEXT NOT NULL,
          previous_version_id TEXT,
          actor TEXT,
          reason TEXT,
          FOREIGN KEY(fact_id) REFERENCES memory_facts(id)
        );
        CREATE TABLE IF NOT EXISTS memory_conflicts (
          id TEXT PRIMARY KEY,
          fact_a_id TEXT NOT NULL,
          fact_b_id TEXT NOT NULL,
          conflict_type TEXT NOT NULL,
          status TEXT NOT NULL,
          winning_fact_id TEXT,
          resolution_strategy TEXT,
          confidence INTEGER DEFAULT 70,
          created_at TEXT NOT NULL,
          resolved_at TEXT,
          evidence TEXT,
          metadata JSON
        );
        CREATE TABLE IF NOT EXISTS schema_meta (
          key TEXT PRIMARY KEY,
          value INTEGER NOT NULL
        );
        INSERT OR IGNORE INTO schema_meta (key, value) VALUES ('schema_version', 0);
        -- Indexes
        CREATE INDEX IF NOT EXISTS idx_facts_class ON memory_facts(class);
        CREATE INDEX IF NOT EXISTS idx_facts_key ON memory_facts(key);
        CREATE INDEX IF NOT EXISTS idx_facts_event ON memory_facts(event_id);
        CREATE INDEX IF NOT EXISTS idx_links_from ON memory_links(from_id);
        CREATE INDEX IF NOT EXISTS idx_links_to ON memory_links(to_id);
        CREATE INDEX IF NOT EXISTS idx_events_archived ON memory_events(archived, created_at);
        CREATE INDEX IF NOT EXISTS idx_vectors_model ON memory_vectors(model);
        CREATE INDEX IF NOT EXISTS idx_vectors_archived ON memory_vectors(archived, updated_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_fact_versions_unique_number
          ON memory_fact_versions(fact_id, version_number);
        CREATE INDEX IF NOT EXISTS idx_fact_versions_fact ON memory_fact_versions(fact_id, version_number);
        CREATE INDEX IF NOT EXISTS idx_conflicts_fact_a ON memory_conflicts(fact_a_id, status);
        CREATE INDEX IF NOT EXISTS idx_conflicts_fact_b ON memory_conflicts(fact_b_id, status);
        CREATE INDEX IF NOT EXISTS idx_conflicts_status ON memory_conflicts(status, created_at);
        CREATE UNIQUE INDEX IF NOT EXISTS idx_conflicts_unique_pair
          ON memory_conflicts(
            CASE WHEN fact_a_id < fact_b_id THEN fact_a_id ELSE fact_b_id END,
            CASE WHEN fact_a_id < fact_b_id THEN fact_b_id ELSE fact_a_id END,
            conflict_type
          );
        """
        self.conn.executescript(schema)
        self._migrate_schema()
        self._ensure_fts_schema()
        self._ensure_sqlite_vec_schema()
        self.conn.commit()

    def _migrate_schema(self):
        current_version = self._schema_version()
        if current_version >= SCHEMA_VERSION:
            return

        fact_columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(memory_facts)").fetchall()
        }
        if "ttl_days" not in fact_columns:
            self.conn.execute("ALTER TABLE memory_facts ADD COLUMN ttl_days INTEGER")
        if "archived" not in fact_columns:
            self.conn.execute("ALTER TABLE memory_facts ADD COLUMN archived INTEGER DEFAULT 0")
        self.conn.execute(
            """DELETE FROM memory_links
               WHERE rowid NOT IN (
                 SELECT MIN(rowid)
                 FROM memory_links
                 GROUP BY from_id, to_id, relation
               )"""
        )
        self.conn.execute(
            """CREATE UNIQUE INDEX IF NOT EXISTS idx_links_unique_relation
               ON memory_links(from_id, to_id, relation)"""
        )
        self.conn.execute(
            """CREATE INDEX IF NOT EXISTS idx_facts_identity
               ON memory_facts(
                 key,
                 class,
                 COALESCE(json_extract(metadata, '$.scope'), 'global'),
                 COALESCE(json_extract(metadata, '$.entity_id'), ''),
                 COALESCE(json_extract(metadata, '$.source_system'), '')
               )"""
        )
        self._backfill_fact_versions()
        self._set_schema_version(SCHEMA_VERSION)

    def _backfill_fact_versions(self) -> None:
        rows = self.conn.execute(
            """
            SELECT f.id, f.event_id, f.value, f.metadata, f.confidence, f.importance, f.created_at
            FROM memory_facts f
            WHERE NOT EXISTS (
              SELECT 1 FROM memory_fact_versions v WHERE v.fact_id = f.id
            )
            ORDER BY f.created_at ASC, f.id ASC
            """
        ).fetchall()
        for row in rows:
            self.conn.execute(
                """
                INSERT INTO memory_fact_versions (
                  id, fact_id, version_number, event_id, value, metadata,
                  confidence, importance, change_type, created_at,
                  previous_version_id, actor, reason
                )
                VALUES (?, ?, 1, ?, ?, ?, ?, ?, 'backfilled', ?, NULL, 'migration', 'schema_v2_backfill')
                """,
                (
                    self._new_id(),
                    row["id"],
                    row["event_id"],
                    row["value"],
                    row["metadata"],
                    row["confidence"],
                    row["importance"],
                    row["created_at"],
                ),
            )

    def _ensure_fts_schema(self):
        fts_columns = {
            row["name"]
            for row in self.conn.execute("PRAGMA table_info(memory_fts)").fetchall()
        }
        if fts_columns and "fact_id" in fts_columns:
            self._install_fts_triggers()
            return

        self.conn.executescript(
            """
            DROP TRIGGER IF EXISTS fts_insert;
            DROP TRIGGER IF EXISTS fts_update;
            DROP TRIGGER IF EXISTS fts_delete;
            DROP TABLE IF EXISTS memory_fts;
            CREATE VIRTUAL TABLE memory_fts USING fts5(
              fact_id UNINDEXED, content, key, class, metadata
            );
            INSERT INTO memory_fts(fact_id, content, key, class, metadata)
              SELECT id, CAST(value AS TEXT), key, class, metadata
              FROM memory_facts
              WHERE archived = 0;
            """
        )
        self._install_fts_triggers()

    def _install_fts_triggers(self):
        self.conn.executescript(
            """
            DROP TRIGGER IF EXISTS fts_insert;
            DROP TRIGGER IF EXISTS fts_update;
            DROP TRIGGER IF EXISTS fts_delete;
            CREATE TRIGGER fts_insert AFTER INSERT ON memory_facts BEGIN
              INSERT INTO memory_fts(fact_id, content, key, class, metadata)
                SELECT NEW.id, CAST(NEW.value AS TEXT), NEW.key, NEW.class, NEW.metadata
                WHERE NEW.archived = 0;
            END;
            CREATE TRIGGER fts_update AFTER UPDATE ON memory_facts BEGIN
              DELETE FROM memory_fts WHERE fact_id = OLD.id;
              INSERT INTO memory_fts(fact_id, content, key, class, metadata)
                SELECT NEW.id, CAST(NEW.value AS TEXT), NEW.key, NEW.class, NEW.metadata
                WHERE NEW.archived = 0;
            END;
            CREATE TRIGGER fts_delete AFTER DELETE ON memory_facts BEGIN
              DELETE FROM memory_fts WHERE fact_id = OLD.id;
            END;
            """
        )

    # ---------------------------------------------------------
    # WRITE POLICY & VALIDATION
    # ---------------------------------------------------------
    def write(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        event = payload.get("event")
        facts = payload.get("facts", [])
        links = payload.get("links", [])
        
        if not event or not facts:
            return {"status": "error", "message": "event and facts are required"}
        if not event.get("content"):
            return {"status": "error", "message": "event.content is required"}
        if not isinstance(facts, list):
            return {"status": "error", "message": "facts must be a list"}
        if not isinstance(links, list):
            return {"status": "error", "message": "links must be a list"}

        now = datetime.now(timezone.utc).isoformat()
        event_id = event.get("id") or self._new_id()

        # 1. Validate & prepare event
        event.setdefault("created_at", now)
        event.setdefault("updated_at", now)
        event.setdefault("archived", 0)
        self._validate_numeric(event, "confidence", 70)
        self._validate_numeric(event, "importance", 50)

        valid_facts = []
        invalid_facts = []
        fact_results = []
        input_to_final_id = {}
        for f in facts:
            if not isinstance(f, dict):
                fact_results.append({
                    "input_id": "",
                    "fact_id": "",
                    "key": "",
                    "class": "",
                    "action": "invalid",
                    "reason": "fact must be an object",
                })
                invalid_facts.append({"fact": repr(f), "reason": "fact must be an object"})
                continue
            input_id = f.get("id") or self._new_id()
            metadata = self._metadata_dict(f.get("metadata"))
            f["id"] = input_id
            f["metadata"] = metadata
            if not f.get("key"):
                fact_results.append({
                    "input_id": input_id,
                    "fact_id": "",
                    "key": "",
                    "class": str(f.get("class") or ""),
                    "action": "invalid",
                    "reason": "key is required",
                })
                invalid_facts.append({"fact": f, "reason": "key is required"})
                continue
            if f.get("class") not in VALID_CLASSES:
                fact_results.append({
                    "input_id": input_id,
                    "fact_id": "",
                    "key": str(f.get("key") or ""),
                    "class": str(f.get("class") or ""),
                    "action": "invalid",
                    "reason": f"class must be one of {sorted(VALID_CLASSES)}",
                })
                invalid_facts.append({"key": f.get("key"), "reason": f"class must be one of {sorted(VALID_CLASSES)}"})
                continue
            if "value" not in f:
                fact_results.append({
                    "input_id": input_id,
                    "fact_id": "",
                    "key": str(f.get("key") or ""),
                    "class": str(f.get("class") or ""),
                    "action": "invalid",
                    "reason": "value is required",
                })
                invalid_facts.append({"key": f.get("key"), "reason": "value is required"})
                continue

            f["event_id"] = event_id
            f.setdefault("created_at", now)
            f.setdefault("updated_at", now)
            self._validate_numeric(f, "confidence", 70)
            self._validate_numeric(f, "importance", 50)

            decay = metadata.get("decay", "slow")
            f.setdefault("ttl_days", DECAY_MAP.get(decay, 365))
            valid_facts.append(f)

        if not valid_facts:
            result = {
                "status": "error",
                "message": "no valid facts to write",
                "fact_results": fact_results,
            }
            if invalid_facts:
                result["warnings"] = {"invalid_facts": invalid_facts}
            return result

        fact_ids = []
        vector_sync_targets = []
        conflict_results = []

        try:
            self.conn.execute(
                """INSERT OR REPLACE INTO memory_events (id, created_at, updated_at, source, event_type, content, metadata, confidence, importance, ttl_days, archived)
                   VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                (event_id, event["created_at"], event["updated_at"], event.get("source"), event.get("event_type"),
                 event["content"], json.dumps(event.get("metadata", {}), ensure_ascii=False), event["confidence"], event["importance"],
                 event.get("ttl_days", 365), event.get("archived", 0))
            )

            # 2. Validate & prepare facts
            for f in valid_facts:
                identity = self._fact_identity(f)
                existing = self.conn.execute(
                    """
                    SELECT id, value, metadata, confidence, importance, event_id
                    FROM memory_facts
                    WHERE key = ?
                      AND class = ?
                      AND COALESCE(json_extract(metadata, '$.scope'), 'global') = ?
                      AND COALESCE(json_extract(metadata, '$.entity_id'), '') = ?
                      AND COALESCE(json_extract(metadata, '$.source_system'), '') = ?
                    ORDER BY archived ASC, updated_at DESC, created_at DESC, id DESC
                    LIMIT 1
                    """,
                    identity
                ).fetchone()

                if existing:
                    new_value = json.dumps(f["value"], ensure_ascii=False)
                    new_metadata = json.dumps(f.get("metadata", {}), ensure_ascii=False)
                    value_changed = self._values_materially_differ(existing["value"], f["value"])
                    should_update = (
                        f["confidence"] >= existing["confidence"]
                        and (
                            f["importance"] >= existing["importance"]
                            or new_value != existing["value"]
                            or new_metadata != existing["metadata"]
                        )
                    )
                    if value_changed and f["confidence"] < existing["confidence"]:
                        if (
                            f["confidence"] >= HIGH_CONFIDENCE_THRESHOLD
                            and existing["confidence"] >= HIGH_CONFIDENCE_THRESHOLD
                        ):
                            archived_fact_id = self._insert_archived_fact_evidence(
                                f,
                                event_id,
                                now,
                                "lower_confidence_high_confidence_contradiction",
                            )
                            conflict_id = self._create_conflict_record(
                                fact_a_id=existing["id"],
                                fact_b_id=archived_fact_id,
                                conflict_type=CONFLICT_TYPE_CONTRADICTS,
                                status=CONFLICT_STATUS_OPEN,
                                winning_fact_id=None,
                                resolution_strategy="needs_review",
                                confidence=min(int(existing["confidence"]), int(f["confidence"])),
                                evidence=f"Incoming fact conflicts with existing canonical fact for scoped identity {identity}",
                                metadata={"scope": f.get("metadata", {}).get("scope", "global")},
                                now=now,
                            )
                            conflict_results.append({
                                "conflict_id": conflict_id,
                                "status": CONFLICT_STATUS_OPEN,
                                "conflict_type": CONFLICT_TYPE_CONTRADICTS,
                                "fact_a_id": existing["id"],
                                "fact_b_id": archived_fact_id,
                            })
                            fact_results.append({
                                "input_id": f["id"],
                                "fact_id": archived_fact_id,
                                "key": f["key"],
                                "class": f["class"],
                                "action": "conflict_opened",
                                "reason": "matched scoped identity but high-confidence values conflict and existing fact has higher confidence",
                                "conflict_id": conflict_id,
                            })
                            f["_final_fact_id"] = archived_fact_id
                        else:
                            fact_results.append({
                                "input_id": f["id"],
                                "fact_id": existing["id"],
                                "key": f["key"],
                                "class": f["class"],
                                "action": "skipped",
                                "reason": "matched scoped identity but existing fact remained the better canonical record",
                            })
                            f["_final_fact_id"] = existing["id"]
                    elif should_update:
                        confidence = max(f["confidence"], existing["confidence"])
                        importance = max(f["importance"], existing["importance"])
                        self.conn.execute(
                            """UPDATE memory_facts
                               SET event_id=?, value=?, confidence=?, importance=?, metadata=?, ttl_days=?, updated_at=?, archived=0
                               WHERE id=?""",
                            (event_id, new_value, confidence, importance,
                             new_metadata, f["ttl_days"], now, existing["id"])
                        )
                        change_type = "superseded" if value_changed else "updated"
                        version_id = self._create_fact_version(
                            fact_id=existing["id"],
                            event_id=event_id,
                            value=f["value"],
                            metadata=f.get("metadata", {}),
                            confidence=confidence,
                            importance=importance,
                            change_type=change_type,
                            actor=str(f.get("metadata", {}).get("source_system") or "memory_tool"),
                            reason="matched scoped identity and write met update rules",
                            created_at=now,
                        )
                        conflict_id = None
                        if value_changed:
                            conflict_id = self._create_conflict_record(
                                fact_a_id=existing["id"],
                                fact_b_id=existing["id"],
                                conflict_type=CONFLICT_TYPE_SUPERSEDES,
                                status=CONFLICT_STATUS_RESOLVED,
                                winning_fact_id=existing["id"],
                                resolution_strategy="incoming_confidence_gte_existing",
                                confidence=confidence,
                                evidence=f"Incoming fact superseded prior version for scoped identity {identity}",
                                metadata={"version_id": version_id, "scope": f.get("metadata", {}).get("scope", "global")},
                                now=now,
                            )
                            conflict_results.append({
                                "conflict_id": conflict_id,
                                "status": CONFLICT_STATUS_RESOLVED,
                                "conflict_type": CONFLICT_TYPE_SUPERSEDES,
                                "fact_a_id": existing["id"],
                                "fact_b_id": existing["id"],
                                "winning_fact_id": existing["id"],
                            })
                        fact_results.append({
                            "input_id": f["id"],
                            "fact_id": existing["id"],
                            "key": f["key"],
                            "class": f["class"],
                            "action": "updated",
                            "reason": "matched scoped identity and write met update rules",
                            "version_id": version_id,
                            "conflict_id": conflict_id,
                        })
                        vector_sync_targets.append({**f, "fact_id": existing["id"]})
                    else:
                        fact_results.append({
                            "input_id": f["id"],
                            "fact_id": existing["id"],
                            "key": f["key"],
                            "class": f["class"],
                            "action": "skipped",
                            "reason": "matched scoped identity but existing fact remained the better canonical record",
                        })
                    final_fact_id = f.pop("_final_fact_id", existing["id"])
                    input_to_final_id[f["id"]] = final_fact_id
                    fact_ids.append(final_fact_id)
                else:
                    self.conn.execute(
                        """INSERT INTO memory_facts (id, event_id, key, value, class, created_at, updated_at, confidence, importance, metadata, ttl_days)
                           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)""",
                        (f["id"], event_id, f["key"], json.dumps(f["value"], ensure_ascii=False), f["class"],
                         now, now, f["confidence"], f["importance"], json.dumps(f.get("metadata", {}), ensure_ascii=False), f["ttl_days"])
                    )
                    version_id = self._create_fact_version(
                        fact_id=f["id"],
                        event_id=event_id,
                        value=f["value"],
                        metadata=f.get("metadata", {}),
                        confidence=f["confidence"],
                        importance=f["importance"],
                        change_type="inserted",
                        actor=str(f.get("metadata", {}).get("source_system") or "memory_tool"),
                        reason="no existing fact matched scoped identity",
                        created_at=now,
                    )
                    input_to_final_id[f["id"]] = f["id"]
                    fact_ids.append(f["id"])
                    fact_results.append({
                        "input_id": f["id"],
                        "fact_id": f["id"],
                        "key": f["key"],
                        "class": f["class"],
                        "action": "inserted",
                        "reason": "no existing fact matched scoped identity",
                        "version_id": version_id,
                    })
                    vector_sync_targets.append({**f, "fact_id": f["id"]})

            # 3. Insert links
            for ln in links:
                from_id = self._resolve_link_id(ln.get("from_id"), input_to_final_id)
                to_id = self._resolve_link_id(ln.get("to_id"), input_to_final_id)
                if not from_id or not to_id or ln.get("relation") not in VALID_RELATIONS:
                    continue
                self.conn.execute(
                    "INSERT OR IGNORE INTO memory_links (id, from_id, to_id, relation, strength, created_at, metadata) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (self._new_id(), from_id, to_id, ln["relation"], ln.get("strength", 50), now, json.dumps(ln.get("metadata", {}), ensure_ascii=False))
                )
                if ln["relation"] == CONFLICT_TYPE_CONTRADICTS:
                    conflict_id = self._create_conflict_record(
                        fact_a_id=from_id,
                        fact_b_id=to_id,
                        conflict_type=CONFLICT_TYPE_CONTRADICTS,
                        status=CONFLICT_STATUS_OPEN,
                        winning_fact_id=None,
                        resolution_strategy="explicit_link",
                        confidence=self._bounded_int(ln.get("strength", 70), 0, 100, 70),
                        evidence="Explicit contradicts link supplied in write payload",
                        metadata=ln.get("metadata", {}),
                        now=now,
                    )
                    conflict_results.append({
                        "conflict_id": conflict_id,
                        "status": CONFLICT_STATUS_OPEN,
                        "conflict_type": CONFLICT_TYPE_CONTRADICTS,
                        "fact_a_id": from_id,
                        "fact_b_id": to_id,
                    })
                elif ln["relation"] == CONFLICT_TYPE_SUPERSEDES:
                    self._archive_fact_as_superseded(to_id, event_id, now, "explicit_supersedes_link")
                    conflict_id = self._create_conflict_record(
                        fact_a_id=from_id,
                        fact_b_id=to_id,
                        conflict_type=CONFLICT_TYPE_SUPERSEDES,
                        status=CONFLICT_STATUS_RESOLVED,
                        winning_fact_id=from_id,
                        resolution_strategy="explicit_link",
                        confidence=self._bounded_int(ln.get("strength", 70), 0, 100, 70),
                        evidence="Explicit supersedes link supplied in write payload",
                        metadata=ln.get("metadata", {}),
                        now=now,
                    )
                    conflict_results.append({
                        "conflict_id": conflict_id,
                        "status": CONFLICT_STATUS_RESOLVED,
                        "conflict_type": CONFLICT_TYPE_SUPERSEDES,
                        "fact_a_id": from_id,
                        "fact_b_id": to_id,
                        "winning_fact_id": from_id,
                    })

            self.conn.commit()
        except Exception:
            self.conn.rollback()
            raise

        result = {"status": "success", "event_id": event_id, "fact_ids": fact_ids}
        result["fact_results"] = fact_results
        if conflict_results:
            result["conflict_results"] = conflict_results
        if vector_sync_targets:
            vector_results = self._sync_fact_vectors(vector_sync_targets)
            result["vector_results"] = vector_results
            vector_errors = [entry for entry in vector_results if entry.get("action") == "error"]
            if vector_errors:
                result.setdefault("warnings", {})["vector_sync"] = vector_errors
        if invalid_facts:
            result.setdefault("warnings", {})["invalid_facts"] = invalid_facts
        return result

    # ---------------------------------------------------------
    # READ / HYBRID RETRIEVAL POLICY
    # ---------------------------------------------------------
    def read(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        filters = self._build_read_filters(payload)
        query = filters["query"]
        query_any = filters["query_any"]
        vector_query = filters["vector_query"]
        vector_model = filters["vector_model"]
        limit = filters["limit"]
        vector_limit = filters["vector_limit"]
        key = filters["key"]
        include_versions = filters["include_versions"]
        include_conflicts = filters["include_conflicts"]
        query_text = " ".join([query, *query_any, vector_query]).strip()

        lexical_where = list(filters["base_where"])
        lexical_params = list(filters["base_params"])
        lexical_terms = []
        if query:
            lexical_terms.append(query)
        lexical_terms.extend(query_any)
        if lexical_terms:
            lexical_facts = self._fetch_lexical_facts(
                lexical_where,
                lexical_params,
                " OR ".join(f"({term})" for term in lexical_terms),
                limit,
            )
        else:
            lexical_facts = []

        vector_facts = self._fetch_vector_facts(
            filters["base_where"],
            filters["base_params"],
            vector_query,
            vector_limit,
            vector_model,
        )

        if not lexical_terms and not vector_query:
            filtered_facts = self._fetch_facts(
                filters["base_where"],
                filters["base_params"],
                "f.importance DESC, f.confidence DESC, f.updated_at DESC, f.id ASC",
                max(limit * 3, limit),
            )
            for fact in filtered_facts:
                importance_component = self._bounded_int(fact.get("importance", 0), 0, 100, 0) / 100.0
                confidence_component = self._bounded_int(fact.get("confidence", 0), 0, 100, 0) / 100.0
                fact["combined_score"] = round(importance_component + confidence_component, 6)
                fact.setdefault("fts_rank", 0)
                fact.setdefault("fts_score", 0.0)
                fact.setdefault("vector_rank", 0)
                fact.setdefault("vector_score", 0.0)
                fact["retrieval_stage"] = "filtered"
            filtered_facts = self._rerank_read_candidates(
                filtered_facts,
                key=key,
                query_text=query_text,
                helpful_for_terms=filters["helpful_for_terms"],
                limit=limit,
            )
            self._postprocess_read_facts(
                filtered_facts,
                include_versions=include_versions,
                include_conflicts=include_conflicts,
            )
            return {"status": "success", "facts": filtered_facts, "count": len(filtered_facts)}

        if not lexical_facts and not vector_facts:
            return {"status": "success", "facts": [], "count": 0}

        merged = self._merge_read_candidates(
            lexical_facts,
            vector_facts,
            key,
            limit,
            query_text=query_text,
            helpful_for_terms=filters["helpful_for_terms"],
        )
        self._postprocess_read_facts(
            merged,
            include_versions=include_versions,
            include_conflicts=include_conflicts,
        )
        return {"status": "success", "facts": merged, "count": len(merged)}

    def graph(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        entity_id = payload.get("entity_id")
        if not entity_id:
            return {"status": "error", "message": "entity_id is required"}
        depth = self._bounded_int(payload.get("depth", 1), 1, 3, 1)
        
        visited, frontier = set(), [entity_id]
        results = []
        
        for _ in range(depth):
            if not frontier: break
            next_frontier = []
            for fid in frontier:
                links = self.conn.execute(
                    """
                    SELECT l.to_id, l.relation, l.strength
                    FROM memory_links l
                    JOIN memory_facts from_fact ON from_fact.id = l.from_id AND from_fact.archived = 0
                    JOIN memory_facts to_fact ON to_fact.id = l.to_id AND to_fact.archived = 0
                    WHERE l.from_id = ?
                    ORDER BY l.created_at ASC, l.id ASC
                    """,
                    (fid,)
                ).fetchall()
                for ln in links:
                    if ln["to_id"] not in visited:
                        next_frontier.append(ln["to_id"])
                        results.append({"from": fid, "to": ln["to_id"], "relation": ln["relation"], "strength": ln["strength"]})
            visited.update(frontier)
            frontier = next_frontier
            
        return {"status": "success", "links": results, "visited_count": len(visited)}

    # ---------------------------------------------------------
    # MAINTENANCE
    # ---------------------------------------------------------
    def rebuild_vectors(self, limit: Optional[int] = None) -> Dict[str, Any]:
        where = ["f.archived = 0"]
        params: List[Any] = []
        sql_limit = ""
        if limit is not None:
            bounded_limit = self._bounded_int(limit, 1, 10000, 10000)
            sql_limit = " LIMIT ?"
            params.append(bounded_limit)

        rows = self.conn.execute(
            f"""
            SELECT f.id, f.id AS fact_id, f.key, f.value, f.class, f.confidence, f.importance,
                   f.metadata, f.archived, e.content AS evidence
            FROM memory_facts f
            JOIN memory_events e ON f.event_id = e.id
            WHERE {' AND '.join(where)}
            ORDER BY f.importance DESC, f.confidence DESC, f.updated_at DESC, f.id ASC
            {sql_limit}
            """,
            params,
        ).fetchall()
        facts = [self._decode_fact_row(row) for row in rows]
        results = self._sync_fact_vectors(facts)
        return {
            "status": "success",
            "backend": VECTOR_BACKEND_SQLITE_VEC if self.sqlite_vec_available else VECTOR_BACKEND_HASH,
            "model": self._vector_model(),
            "candidate_count": len(facts),
            "vector_results": results,
            "errors": [item for item in results if item.get("action") == "error"],
        }

    def cleanup(self) -> Dict[str, Any]:
        now = datetime.now(timezone.utc)
        expiring_rows = self.conn.execute(
            """
            SELECT id, event_id, value, metadata, confidence, importance
            FROM memory_facts
            WHERE archived = 0
              AND datetime(COALESCE(updated_at, created_at), '+' || COALESCE(ttl_days, 365) || ' days') < datetime('now')
            """
        ).fetchall()
        # Archive expired facts
        archived_count = self.conn.execute(
            """UPDATE memory_facts
               SET archived = 1, updated_at = ?
               WHERE archived = 0
                  AND datetime(COALESCE(updated_at, created_at), '+' || COALESCE(ttl_days, 365) || ' days') < datetime('now')""",
            (now.isoformat(),)
        ).rowcount
        for row in expiring_rows:
            self._create_fact_version(
                fact_id=row["id"],
                event_id=row["event_id"],
                value=row["value"],
                metadata=row["metadata"],
                confidence=row["confidence"],
                importance=row["importance"],
                change_type="archived",
                actor="memory_tool",
                reason="ttl_expired",
                created_at=now.isoformat(),
            )
        self.conn.execute(
            """UPDATE memory_vectors
               SET archived = 1, updated_at = ?
               WHERE archived = 0
                 AND fact_id IN (SELECT id FROM memory_facts WHERE archived = 1)""",
            (now.isoformat(),),
        )
        if self.sqlite_vec_available:
            self.conn.execute(
                f"""DELETE FROM {SQLITE_VEC_INDEX_TABLE}
                    WHERE fact_id IN (SELECT id FROM memory_facts WHERE archived = 1)"""
            )
        self.conn.commit()
        return {"status": "success", "archived_count": archived_count}

    # ---------------------------------------------------------
    # HELPERS
    # ---------------------------------------------------------
    def _validate_numeric(self, d: dict, key: str, default: int):
        val = d.get(key, default)
        try:
            d[key] = max(0, min(100, int(val)))
        except (ValueError, TypeError):
            d[key] = default

    def _bounded_int(self, value: Any, minimum: int, maximum: int, default: int) -> int:
        try:
            return max(minimum, min(maximum, int(value)))
        except (ValueError, TypeError):
            return default

    def _new_id(self) -> str:
        if hasattr(uuid, "uuid7"):
            return str(uuid.uuid7())
        return str(uuid.uuid4())

    def _decode_json_field(self, raw: Any) -> Any:
        if raw in (None, ""):
            return {}
        try:
            return json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return raw

    def _decode_fact_row(self, row: sqlite3.Row) -> Dict[str, Any]:
        fact = dict(row)
        fact["value"] = self._decode_json_field(fact.get("value"))
        fact["metadata"] = self._decode_json_field(fact.get("metadata"))
        return fact

    def _fact_exists(self, fact_id: str) -> bool:
        row = self.conn.execute(
            "SELECT 1 FROM memory_facts WHERE id = ? LIMIT 1",
            (fact_id,),
        ).fetchone()
        return row is not None

    def _normalize_fact_value_for_compare(self, value: Any) -> str:
        decoded = self._decode_json_field(value) if isinstance(value, str) else value
        if isinstance(decoded, dict):
            return json.dumps(decoded, ensure_ascii=False, sort_keys=True, separators=(",", ":")).casefold()
        if isinstance(decoded, list):
            return json.dumps(decoded, ensure_ascii=False, sort_keys=True, separators=(",", ":")).casefold()
        return self._normalize_text(decoded)

    def _values_materially_differ(self, existing_value: Any, incoming_value: Any) -> bool:
        return self._normalize_fact_value_for_compare(existing_value) != self._normalize_fact_value_for_compare(incoming_value)

    def _latest_fact_version(self, fact_id: str) -> Optional[sqlite3.Row]:
        return self.conn.execute(
            """
            SELECT id, version_number
            FROM memory_fact_versions
            WHERE fact_id = ?
            ORDER BY version_number DESC, created_at DESC, id DESC
            LIMIT 1
            """,
            (fact_id,),
        ).fetchone()

    def _create_fact_version(
        self,
        *,
        fact_id: str,
        event_id: Optional[str],
        value: Any,
        metadata: Any,
        confidence: int,
        importance: int,
        change_type: str,
        actor: Optional[str],
        reason: str,
        created_at: Optional[str] = None,
    ) -> str:
        latest = self._latest_fact_version(fact_id)
        version_number = int(latest["version_number"]) + 1 if latest else 1
        previous_version_id = latest["id"] if latest else None
        version_id = self._new_id()
        self.conn.execute(
            """
            INSERT INTO memory_fact_versions (
              id, fact_id, version_number, event_id, value, metadata,
              confidence, importance, change_type, created_at,
              previous_version_id, actor, reason
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                version_id,
                fact_id,
                version_number,
                event_id,
                value if isinstance(value, str) else json.dumps(value, ensure_ascii=False),
                metadata if isinstance(metadata, str) else json.dumps(metadata or {}, ensure_ascii=False),
                self._bounded_int(confidence, 0, 100, 70),
                self._bounded_int(importance, 0, 100, 50),
                change_type,
                created_at or datetime.now(timezone.utc).isoformat(),
                previous_version_id,
                actor,
                reason,
            ),
        )
        return version_id

    def _create_conflict_record(
        self,
        *,
        fact_a_id: str,
        fact_b_id: str,
        conflict_type: str,
        status: str,
        winning_fact_id: Optional[str],
        resolution_strategy: str,
        confidence: int,
        evidence: str,
        metadata: Optional[Dict[str, Any]] = None,
        now: Optional[str] = None,
    ) -> Optional[str]:
        if not fact_a_id or not fact_b_id:
            return None
        if fact_a_id == fact_b_id and conflict_type != CONFLICT_TYPE_SUPERSEDES:
            return None
        created_at = now or datetime.now(timezone.utc).isoformat()
        existing = self.conn.execute(
            """
            SELECT id FROM memory_conflicts
            WHERE ((fact_a_id = ? AND fact_b_id = ?) OR (fact_a_id = ? AND fact_b_id = ?))
              AND conflict_type = ?
            LIMIT 1
            """,
            (fact_a_id, fact_b_id, fact_b_id, fact_a_id, conflict_type),
        ).fetchone()
        if existing:
            self.conn.execute(
                """
                UPDATE memory_conflicts
                SET status = ?, winning_fact_id = ?, resolution_strategy = ?,
                    confidence = ?, resolved_at = CASE WHEN ? = 'resolved' THEN ? ELSE resolved_at END,
                    evidence = ?, metadata = ?
                WHERE id = ?
                """,
                (
                    status,
                    winning_fact_id,
                    resolution_strategy,
                    self._bounded_int(confidence, 0, 100, 70),
                    status,
                    created_at,
                    evidence,
                    json.dumps(metadata or {}, ensure_ascii=False),
                    existing["id"],
                ),
            )
            return existing["id"]

        conflict_id = self._new_id()
        self.conn.execute(
            """
            INSERT INTO memory_conflicts (
              id, fact_a_id, fact_b_id, conflict_type, status, winning_fact_id,
              resolution_strategy, confidence, created_at, resolved_at, evidence, metadata
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                conflict_id,
                fact_a_id,
                fact_b_id,
                conflict_type,
                status,
                winning_fact_id,
                resolution_strategy,
                self._bounded_int(confidence, 0, 100, 70),
                created_at,
                created_at if status == CONFLICT_STATUS_RESOLVED else None,
                evidence,
                json.dumps(metadata or {}, ensure_ascii=False),
            ),
        )
        return conflict_id

    def _conflict_summary_for_fact(self, fact_id: str) -> Dict[str, Any]:
        rows = self.conn.execute(
            """
            SELECT status, conflict_type, COUNT(*) AS count
            FROM memory_conflicts
            WHERE fact_a_id = ? OR fact_b_id = ?
            GROUP BY status, conflict_type
            """,
            (fact_id, fact_id),
        ).fetchall()
        open_count = 0
        resolved_count = 0
        types = []
        for row in rows:
            count = int(row["count"] or 0)
            if row["status"] == CONFLICT_STATUS_OPEN:
                open_count += count
            elif row["status"] == CONFLICT_STATUS_RESOLVED:
                resolved_count += count
            conflict_type = str(row["conflict_type"] or "")
            if conflict_type and conflict_type not in types:
                types.append(conflict_type)
        status = CONFLICT_STATUS_OPEN if open_count else (CONFLICT_STATUS_RESOLVED if resolved_count else "")
        return {
            "conflict_status": status,
            "open_conflict_count": open_count,
            "resolved_conflict_count": resolved_count,
            "conflict_types": types,
        }

    def _fetch_fact_versions(self, fact_id: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT id, fact_id, version_number, event_id, value, metadata,
                   confidence, importance, change_type, created_at,
                   previous_version_id, actor, reason
            FROM memory_fact_versions
            WHERE fact_id = ?
            ORDER BY version_number ASC
            """,
            (fact_id,),
        ).fetchall()
        versions = []
        for row in rows:
            version = dict(row)
            version["value"] = self._decode_json_field(version.get("value"))
            version["metadata"] = self._decode_json_field(version.get("metadata"))
            versions.append(version)
        return versions

    def _fetch_fact_conflicts(self, fact_id: str) -> List[Dict[str, Any]]:
        rows = self.conn.execute(
            """
            SELECT id, fact_a_id, fact_b_id, conflict_type, status, winning_fact_id,
                   resolution_strategy, confidence, created_at, resolved_at, evidence, metadata
            FROM memory_conflicts
            WHERE fact_a_id = ? OR fact_b_id = ?
            ORDER BY status ASC, created_at DESC, id ASC
            """,
            (fact_id, fact_id),
        ).fetchall()
        conflicts = []
        for row in rows:
            conflict = dict(row)
            conflict["metadata"] = self._decode_json_field(conflict.get("metadata"))
            conflicts.append(conflict)
        return conflicts

    def _insert_archived_fact_evidence(self, fact: Dict[str, Any], event_id: str, now: str, reason: str) -> str:
        metadata = dict(fact.get("metadata") or {})
        metadata["archived_reason"] = reason
        fact_id = fact["id"]
        self.conn.execute(
            """
            INSERT INTO memory_facts (
              id, event_id, key, value, class, created_at, updated_at,
              confidence, importance, metadata, ttl_days, archived
            )
            VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
            """,
            (
                fact_id,
                event_id,
                fact["key"],
                json.dumps(fact["value"], ensure_ascii=False),
                fact["class"],
                now,
                now,
                fact["confidence"],
                fact["importance"],
                json.dumps(metadata, ensure_ascii=False),
                fact["ttl_days"],
            ),
        )
        self._create_fact_version(
            fact_id=fact_id,
            event_id=event_id,
            value=fact["value"],
            metadata=metadata,
            confidence=fact["confidence"],
            importance=fact["importance"],
            change_type="conflict_opened",
            actor=str(fact.get("metadata", {}).get("source_system") or "memory_tool"),
            reason=reason,
            created_at=now,
        )
        return fact_id

    def _resolve_link_id(self, raw_id: Any, input_to_final_id: Dict[str, str]) -> Optional[str]:
        if raw_id in (None, ""):
            return None
        text_id = str(raw_id)
        mapped = input_to_final_id.get(text_id)
        if mapped:
            return mapped
        return text_id if self._fact_exists(text_id) else None

    def _archive_fact_as_superseded(self, fact_id: str, event_id: str, now: str, reason: str) -> None:
        row = self.conn.execute(
            """
            SELECT id, event_id, value, metadata, confidence, importance
            FROM memory_facts
            WHERE id = ?
            LIMIT 1
            """,
            (fact_id,),
        ).fetchone()
        if not row:
            return
        metadata = self._decode_json_field(row["metadata"])
        if not isinstance(metadata, dict):
            metadata = {}
        metadata["archived_reason"] = reason
        self.conn.execute(
            "UPDATE memory_facts SET archived = 1, updated_at = ?, metadata = ? WHERE id = ?",
            (now, json.dumps(metadata, ensure_ascii=False), fact_id),
        )
        self._create_fact_version(
            fact_id=fact_id,
            event_id=event_id or row["event_id"],
            value=row["value"],
            metadata=metadata,
            confidence=row["confidence"],
            importance=row["importance"],
            change_type="superseded",
            actor="memory_tool",
            reason=reason,
            created_at=now,
        )
        self.conn.execute(
            "UPDATE memory_vectors SET archived = 1, updated_at = ? WHERE fact_id = ?",
            (now, fact_id),
        )
        self._delete_sqlite_vec_index(fact_id)

    @staticmethod
    def _normalize_string_list(value: Any) -> List[str]:
        if value in (None, ""):
            return []
        if isinstance(value, list):
            raw_items = value
        else:
            raw_items = [value]
        normalized = []
        for item in raw_items:
            text = str(item).strip()
            if text:
                normalized.append(text)
        return normalized

    @staticmethod
    def _normalize_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip().casefold()

    @staticmethod
    def _coerce_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if value in (None, "", 0, "0", "false", "False", "no", "No"):
            return False
        return bool(value)

    @staticmethod
    def _listify(value: Any) -> List[str]:
        if value in (None, ""):
            return []
        if isinstance(value, list):
            return [str(item) for item in value if item is not None and str(item).strip()]
        return [str(value)]

    @staticmethod
    def _stringify_fact_value(value: Any) -> str:
        if value is None:
            return ""
        if isinstance(value, dict):
            for candidate_key in ("summary", "recommendation", "decision", "value", "answer"):
                candidate = value.get(candidate_key)
                if candidate not in (None, ""):
                    return str(candidate)
            return json.dumps(value, ensure_ascii=False, sort_keys=True)
        if isinstance(value, list):
            return ", ".join(str(item) for item in value if item is not None)
        return str(value)

    @staticmethod
    def _hash_text(text: str) -> str:
        return hashlib.sha256(text.encode("utf-8")).hexdigest()

    def _vector_model(self) -> str:
        if self.sqlite_vec_available and self.vector_backend != VECTOR_BACKEND_HASH:
            return self.semantic_model_name
        return HASH_VECTOR_MODEL

    @staticmethod
    def _vector_dimensions() -> int:
        return VECTOR_DIMENSIONS

    def _semantic_cache_dir(self) -> str:
        configured = os.getenv(VECTOR_CACHE_ENV, "").strip()
        if configured:
            return configured
        return str(PROJECT_ROOT / ".model_cache" / "sentence-transformers")

    def _semantic_model_available(self) -> bool:
        return self.sqlite_vec_available and self.vector_backend != VECTOR_BACKEND_HASH

    def _load_sentence_transformer(self):
        if not self._semantic_model_available():
            return None
        if (
            MemoryBrain._sentence_transformer_model is not None
            and MemoryBrain._sentence_transformer_model_name == self.semantic_model_name
        ):
            return MemoryBrain._sentence_transformer_model

        try:
            from sentence_transformers import SentenceTransformer  # type: ignore

            cache_dir = self._semantic_cache_dir()
            Path(cache_dir).mkdir(parents=True, exist_ok=True)
            model = SentenceTransformer(self.semantic_model_name, cache_folder=cache_dir)
            MemoryBrain._sentence_transformer_model = model
            MemoryBrain._sentence_transformer_model_name = self.semantic_model_name
            return model
        except Exception as exc:
            self.embedding_error = str(exc)
            if self.vector_backend == VECTOR_BACKEND_SQLITE_VEC:
                raise RuntimeError(f"semantic embedding model unavailable: {exc}") from exc
            return None

    def _vector_text_for_fact(self, fact: Dict[str, Any]) -> str:
        metadata = fact.get("metadata") or {}
        parts = [
            fact.get("key", ""),
            fact.get("class", ""),
            self._stringify_fact_value(fact.get("value")),
            fact.get("evidence", ""),
            " ".join(self._listify(metadata.get("helpful_for"))),
            " ".join(self._listify(metadata.get("tags"))),
            metadata.get("scope", ""),
            metadata.get("entity_id", ""),
            metadata.get("source_system", ""),
        ]
        return self._normalize_text(" ".join(part for part in parts if part))

    def _should_embed_fact(self, fact: Dict[str, Any]) -> bool:
        if self._coerce_bool(fact.get("archived")):
            return False
        importance = self._bounded_int(fact.get("importance", 0), 0, 100, 0)
        confidence = self._bounded_int(fact.get("confidence", 0), 0, 100, 0)
        if importance < 70 or confidence < 70:
            return False
        metadata = fact.get("metadata") or {}
        if self._normalize_text(metadata.get("decay", "slow")) == "fast":
            return False
        return self._normalize_text(fact.get("class", "")) in {
            "technical_decision",
            "workflow_rule",
            "business_fact",
            "product_fact",
            "pricing_fact",
            "constraint",
        }

    def _build_embedding(self, text: str) -> Tuple[Any, str, int, str]:
        model = self._load_sentence_transformer()
        if model is not None:
            embedding = model.encode(
                text,
                normalize_embeddings=True,
                convert_to_numpy=True,
                show_progress_bar=False,
            )
            if np is not None:
                embedding = np.asarray(embedding, dtype=np.float32)
                if int(embedding.size) != VECTOR_DIMENSIONS:
                    raise RuntimeError(
                        f"embedding dimension mismatch: expected {VECTOR_DIMENSIONS}, got {int(embedding.size)}"
                    )
                return embedding, self.semantic_model_name, int(embedding.size), VECTOR_BACKEND_SQLITE_VEC
            embedding_list = [float(value) for value in embedding]
            if len(embedding_list) != VECTOR_DIMENSIONS:
                raise RuntimeError(
                    f"embedding dimension mismatch: expected {VECTOR_DIMENSIONS}, got {len(embedding_list)}"
                )
            return embedding_list, self.semantic_model_name, len(embedding_list), VECTOR_BACKEND_SQLITE_VEC

        embedding = self._embed_text(text)
        return embedding, HASH_VECTOR_MODEL, self._vector_dimensions(), VECTOR_BACKEND_HASH

    def _embed_text(self, text: str):
        dim = VECTOR_DIMENSIONS
        tokens = re.findall(r"[a-z0-9]+", self._normalize_text(text))
        if np is not None:
            vector = np.zeros(dim, dtype=np.float32)
            for token in tokens:
                features = [f"w:{token}"]
                if len(token) >= 3:
                    features.extend(f"t:{token[i:i+3]}" for i in range(len(token) - 2))
                for feature in features:
                    digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
                    idx = int.from_bytes(digest[:4], "little") % dim
                    sign = 1.0 if digest[4] & 1 else -1.0
                    weight = 1.0 + min(len(feature) / 24.0, 1.5)
                    vector[idx] += sign * weight
            norm = float(np.linalg.norm(vector))
            if norm > 0:
                vector /= norm
            return vector

        vector = array("f", [0.0] * dim)
        for token in tokens:
            features = [f"w:{token}"]
            if len(token) >= 3:
                features.extend(f"t:{token[i:i+3]}" for i in range(len(token) - 2))
            for feature in features:
                digest = hashlib.blake2b(feature.encode("utf-8"), digest_size=8).digest()
                idx = int.from_bytes(digest[:4], "little") % dim
                sign = 1.0 if digest[4] & 1 else -1.0
                weight = 1.0 + min(len(feature) / 24.0, 1.5)
                vector[idx] += sign * weight
        norm = sum(value * value for value in vector) ** 0.5
        if norm > 0:
            for i, value in enumerate(vector):
                vector[i] = value / norm
        return vector

    def _serialize_embedding(self, embedding: Any) -> bytes:
        if np is not None and isinstance(embedding, np.ndarray):
            return np.asarray(embedding, dtype=np.float32).tobytes()
        if isinstance(embedding, array):
            return embedding.tobytes()
        if isinstance(embedding, (list, tuple)):
            return array("f", [float(v) for v in embedding]).tobytes()
        raise TypeError("unsupported embedding type")

    def _deserialize_embedding(self, raw: Any):
        if raw in (None, b"", ""):
            return None
        if np is not None:
            return np.frombuffer(raw, dtype=np.float32)
        return array("f", raw)

    def _embedding_similarity(self, query_embedding: Any, stored_embedding: Any) -> float:
        if query_embedding is None or stored_embedding is None:
            return 0.0
        if np is not None:
            query_vec = query_embedding if isinstance(query_embedding, np.ndarray) else np.asarray(query_embedding, dtype=np.float32)
            stored_vec = stored_embedding if isinstance(stored_embedding, np.ndarray) else np.frombuffer(stored_embedding, dtype=np.float32)
            if query_vec.size == 0 or stored_vec.size == 0 or query_vec.size != stored_vec.size:
                return 0.0
            return float(np.dot(query_vec, stored_vec))
        if isinstance(query_embedding, array):
            query_vec = query_embedding
        else:
            query_vec = array("f", query_embedding)
        if isinstance(stored_embedding, array):
            stored_vec = stored_embedding
        else:
            stored_vec = array("f", stored_embedding)
        if len(query_vec) != len(stored_vec) or not query_vec:
            return 0.0
        return float(sum(a * b for a, b in zip(query_vec, stored_vec)))

    def _upsert_sqlite_vec_index(self, fact_id: str, embedding: Any) -> None:
        if not self.sqlite_vec_available:
            return
        self.conn.execute(f"DELETE FROM {SQLITE_VEC_INDEX_TABLE} WHERE fact_id = ?", (fact_id,))
        self.conn.execute(
            f"INSERT INTO {SQLITE_VEC_INDEX_TABLE}(fact_id, fact_embedding) VALUES (?, ?)",
            (fact_id, self._sqlite_vec_embedding_value(embedding)),
        )

    def _delete_sqlite_vec_index(self, fact_id: str) -> None:
        if not self.sqlite_vec_available:
            return
        self.conn.execute(f"DELETE FROM {SQLITE_VEC_INDEX_TABLE} WHERE fact_id = ?", (fact_id,))

    def _sqlite_vec_embedding_value(self, embedding: Any) -> Any:
        if np is not None:
            return np.asarray(embedding, dtype=np.float32)
        return self._serialize_embedding(embedding)

    def _sync_fact_vectors(self, facts: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        now = datetime.now(timezone.utc).isoformat()
        results = []
        for fact in facts:
            fact_id = fact.get("fact_id") or fact.get("id")
            if not fact_id:
                continue
            try:
                if not self._should_embed_fact(fact):
                    self.conn.execute(
                        "UPDATE memory_vectors SET archived = 1, updated_at = ? WHERE fact_id = ?",
                        (now, fact_id),
                    )
                    self._delete_sqlite_vec_index(fact_id)
                    results.append({"fact_id": fact_id, "action": "archived"})
                    continue

                vector_text = self._vector_text_for_fact(fact)
                content_hash = self._hash_text(vector_text)
                embedding, model, dimensions, backend = self._build_embedding(vector_text)
                existing = self.conn.execute(
                    "SELECT content_hash, model, dimensions, archived FROM memory_vectors WHERE fact_id = ? LIMIT 1",
                    (fact_id,),
                ).fetchone()
                if (
                    existing
                    and existing["content_hash"] == content_hash
                    and existing["model"] == model
                    and int(existing["dimensions"] or 0) == int(dimensions)
                    and int(existing["archived"] or 0) == 0
                ):
                    if backend == VECTOR_BACKEND_SQLITE_VEC:
                        self._upsert_sqlite_vec_index(fact_id, embedding)
                    else:
                        self._delete_sqlite_vec_index(fact_id)
                    results.append({"fact_id": fact_id, "action": "unchanged", "model": model, "backend": backend})
                    continue

                self.conn.execute(
                    """
                    INSERT INTO memory_vectors (fact_id, embedding, model, dimensions, content_hash, created_at, updated_at, archived)
                    VALUES (?, ?, ?, ?, ?, ?, ?, 0)
                    ON CONFLICT(fact_id) DO UPDATE SET
                      embedding = excluded.embedding,
                      model = excluded.model,
                      dimensions = excluded.dimensions,
                      content_hash = excluded.content_hash,
                      updated_at = excluded.updated_at,
                      archived = 0
                    """,
                    (
                        fact_id,
                        self._serialize_embedding(embedding),
                        model,
                        dimensions,
                        content_hash,
                        now,
                        now,
                    ),
                )
                if backend == VECTOR_BACKEND_SQLITE_VEC:
                    self._upsert_sqlite_vec_index(fact_id, embedding)
                else:
                    self._delete_sqlite_vec_index(fact_id)
                results.append({"fact_id": fact_id, "action": "upserted", "model": model, "backend": backend})
            except Exception as exc:
                results.append({"fact_id": fact_id, "action": "error", "error": str(exc)})
        self.conn.commit()
        return results

    def _build_read_filters(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        query = self._sanitize_fts_query(payload.get("query", ""))
        query_any = [
            sanitized
            for term in self._normalize_string_list(payload.get("query_any"))
            if (sanitized := self._sanitize_fts_query(term))
        ]
        key = payload.get("key")
        cls = payload.get("class")
        classes = self._normalize_string_list(payload.get("classes"))
        helpful_for = payload.get("helpful_for")
        helpful_for_any = self._normalize_string_list(payload.get("helpful_for_any"))
        scope = payload.get("scope")
        scopes = self._normalize_string_list(payload.get("scopes"))
        entity_id = payload.get("entity_id")
        source_system = payload.get("source_system")
        min_conf = self._bounded_int(payload.get("min_confidence", 0), 0, 100, 0)
        min_imp = self._bounded_int(payload.get("min_importance", 0), 0, 100, 0)
        limit = self._bounded_int(payload.get("limit", 10), 1, 50, 10)
        vector_limit = self._bounded_int(payload.get("vector_limit", limit), 1, 50, limit)
        vector_query = str(payload.get("vector_query") or "").strip()
        vector_model = str(payload.get("vector_model") or self._vector_model()).strip() or self._vector_model()
        include_versions = self._coerce_bool(payload.get("include_versions"))
        include_conflicts = self._coerce_bool(payload.get("include_conflicts"))
        include_superseded = self._coerce_bool(payload.get("include_superseded"))

        base_where = ["f.confidence >= ?", "f.importance >= ?"]
        base_params = [min_conf, min_imp]
        if not include_superseded:
            base_where.insert(0, "f.archived = 0")

        if key:
            base_where.append("f.key = ?")
            base_params.append(key)
        if classes:
            if len(classes) == 1:
                base_where.append("f.class = ?")
                base_params.append(classes[0])
            else:
                base_where.append(f"f.class IN ({','.join('?' for _ in classes)})")
                base_params.extend(classes)
        elif cls:
            base_where.append("f.class = ?")
            base_params.append(cls)
        if scopes:
            base_where.append(
                f"COALESCE(json_extract(f.metadata, '$.scope'), 'global') IN ({','.join('?' for _ in scopes)})"
            )
            base_params.extend(scopes)
        elif scope is not None:
            base_where.append("COALESCE(json_extract(f.metadata, '$.scope'), 'global') = ?")
            base_params.append(str(scope))
        if entity_id is not None:
            base_where.append("COALESCE(json_extract(f.metadata, '$.entity_id'), '') = ?")
            base_params.append(str(entity_id))
        if source_system is not None:
            base_where.append("COALESCE(json_extract(f.metadata, '$.source_system'), '') = ?")
            base_params.append(str(source_system))
        helpful_for_terms = list(helpful_for_any)
        if helpful_for:
            helpful_for_terms.append(str(helpful_for))
        if helpful_for_terms:
            helpful_clauses = []
            for term in helpful_for_terms:
                helpful_clauses.append("json_extract(f.metadata, '$.helpful_for') LIKE ?")
                base_params.append(f'%"{term}"%')
            base_where.append("(" + " OR ".join(helpful_clauses) + ")")

        return {
            "query": query,
            "query_any": query_any,
            "vector_query": vector_query,
            "vector_model": vector_model,
            "limit": limit,
            "vector_limit": vector_limit,
            "key": key,
            "include_versions": include_versions,
            "include_conflicts": include_conflicts,
            "include_superseded": include_superseded,
            "helpful_for_terms": helpful_for_terms,
            "base_where": base_where,
            "base_params": base_params,
        }

    def _fetch_facts(self, where_clauses: List[str], params: List[Any], order_by: str, limit: int) -> List[Dict[str, Any]]:
        sql = f"""
          SELECT f.id, f.key, f.value, f.class, f.confidence, f.importance,
                 f.metadata, f.created_at, f.updated_at, f.archived, e.content AS evidence
          FROM memory_facts f
          JOIN memory_events e ON f.event_id = e.id
          WHERE {' AND '.join(where_clauses)}
          ORDER BY {order_by}
          LIMIT ?
        """
        rows = self.conn.execute(sql, [*params, limit]).fetchall()
        return [self._decode_fact_row(r) for r in rows]

    def _fetch_lexical_facts(self, base_where: List[str], base_params: List[Any], lexical_query: str, limit: int) -> List[Dict[str, Any]]:
        if not lexical_query:
            return []

        sql = f"""
          SELECT f.id, f.key, f.value, f.class, f.confidence, f.importance,
                 f.metadata, f.created_at, f.updated_at, f.archived, e.content AS evidence,
                 bm25(memory_fts) AS fts_bm25
          FROM memory_fts
          JOIN memory_facts f ON f.id = memory_fts.fact_id
          JOIN memory_events e ON f.event_id = e.id
          WHERE memory_fts MATCH ?
            AND {' AND '.join(base_where)}
          ORDER BY bm25(memory_fts) ASC, f.importance DESC, f.confidence DESC, f.updated_at DESC, f.id ASC
          LIMIT ?
        """
        rows = self.conn.execute(sql, [lexical_query, *base_params, limit]).fetchall()
        facts = []
        for rank, row in enumerate(rows, start=1):
            fact = self._decode_fact_row(row)
            fact["fts_rank"] = rank
            fact["fts_bm25"] = float(row["fts_bm25"] or 0.0)
            facts.append(fact)
        return facts

    def _fetch_vector_facts(self, base_where: List[str], base_params: List[Any], vector_query: str, vector_limit: int, vector_model: str) -> List[Dict[str, Any]]:
        if not vector_query:
            return []

        query_embedding, model, dimensions, backend = self._build_embedding(vector_query)
        if backend == VECTOR_BACKEND_SQLITE_VEC:
            facts = self._fetch_sqlite_vec_facts(
                base_where,
                base_params,
                query_embedding,
                vector_limit,
                model,
                dimensions,
            )
            if facts:
                return facts
            semantic_facts = self._fetch_bruteforce_vector_facts(
                base_where,
                base_params,
                query_embedding,
                vector_limit,
                model,
            )
            if semantic_facts:
                return semantic_facts
            return self._fetch_bruteforce_vector_facts(
                base_where,
                base_params,
                self._embed_text(vector_query),
                vector_limit,
                HASH_VECTOR_MODEL,
            )

        return self._fetch_bruteforce_vector_facts(
            base_where,
            base_params,
            query_embedding,
            vector_limit,
            model if backend == VECTOR_BACKEND_HASH else vector_model,
        )

    def _fetch_sqlite_vec_facts(
        self,
        base_where: List[str],
        base_params: List[Any],
        query_embedding: Any,
        vector_limit: int,
        model: str,
        dimensions: int,
    ) -> List[Dict[str, Any]]:
        where_clauses = list(base_where)
        params = list(base_params)
        where_clauses.append("v.archived = 0")
        where_clauses.append("v.model = ?")
        where_clauses.append("v.dimensions = ?")
        params.extend([model, dimensions])

        sql = f"""
          WITH vector_matches AS (
            SELECT fact_id, distance
            FROM {SQLITE_VEC_INDEX_TABLE}
            WHERE fact_embedding MATCH ?
              AND k = ?
          )
          SELECT f.id, f.key, f.value, f.class, f.confidence, f.importance,
                 f.metadata, f.created_at, f.updated_at, f.archived, e.content AS evidence,
                 vector_matches.distance AS vector_distance, v.model AS vector_model, v.dimensions AS vector_dimensions
          FROM vector_matches
          JOIN memory_facts f ON f.id = vector_matches.fact_id
          JOIN memory_events e ON f.event_id = e.id
          JOIN memory_vectors v ON v.fact_id = f.id
          WHERE {' AND '.join(where_clauses)}
          ORDER BY vector_matches.distance ASC, f.importance DESC, f.confidence DESC, f.updated_at DESC, f.id ASC
        """
        rows = self.conn.execute(
            sql,
            [self._sqlite_vec_embedding_value(query_embedding), max(vector_limit * 6, vector_limit), *params],
        ).fetchall()
        facts = []
        for rank, row in enumerate(rows, start=1):
            fact = self._decode_fact_row(row)
            distance = float(row["vector_distance"] or 0.0)
            fact["vector_rank"] = rank
            fact["vector_score"] = 1.0 / (1.0 + max(distance, 0.0))
            fact["vector_distance"] = distance
            fact["vector_model"] = row["vector_model"]
            fact["vector_dimensions"] = row["vector_dimensions"]
            facts.append(fact)
        return facts[:vector_limit]

    def _fetch_bruteforce_vector_facts(
        self,
        base_where: List[str],
        base_params: List[Any],
        query_embedding: Any,
        vector_limit: int,
        vector_model: str,
    ) -> List[Dict[str, Any]]:
        where_clauses = list(base_where)
        params = list(base_params)
        where_clauses.append("v.archived = 0")
        where_clauses.append("v.model = ?")
        params.append(vector_model)

        sql = f"""
          SELECT f.id, f.key, f.value, f.class, f.confidence, f.importance,
                 f.metadata, f.created_at, f.updated_at, f.archived, e.content AS evidence,
                 v.embedding AS embedding_blob, v.model AS vector_model, v.dimensions AS vector_dimensions
          FROM memory_facts f
          JOIN memory_events e ON f.event_id = e.id
          JOIN memory_vectors v ON v.fact_id = f.id
          WHERE {' AND '.join(where_clauses)}
          ORDER BY f.importance DESC, f.confidence DESC, f.updated_at DESC, f.id ASC
          LIMIT ?
        """
        rows = self.conn.execute(sql, [*params, max(vector_limit * 6, vector_limit)]).fetchall()
        scored = []
        for rank, row in enumerate(rows, start=1):
            fact = self._decode_fact_row(row)
            embedding = self._deserialize_embedding(row["embedding_blob"])
            score = self._embedding_similarity(query_embedding, embedding)
            fact["vector_rank"] = rank
            fact["vector_score"] = float(score)
            fact["vector_model"] = row["vector_model"]
            fact["vector_dimensions"] = row["vector_dimensions"]
            scored.append(fact)

        scored.sort(key=lambda item: (item.get("vector_score", 0.0), int(item.get("importance", 0)), int(item.get("confidence", 0))), reverse=True)
        for idx, fact in enumerate(scored, start=1):
            fact["vector_rank"] = idx
        return scored[:vector_limit]

    def _merge_read_candidates(
        self,
        lexical_facts: List[Dict[str, Any]],
        vector_facts: List[Dict[str, Any]],
        key: Any,
        limit: int,
        query_text: str = "",
        helpful_for_terms: Optional[List[str]] = None,
    ) -> List[Dict[str, Any]]:
        merged: Dict[str, Dict[str, Any]] = {}

        for rank, fact in enumerate(lexical_facts, start=1):
            fact_id = str(fact.get("id"))
            entry = merged.setdefault(fact_id, fact)
            entry["fts_rank"] = rank
            entry["fts_score"] = 1.0 / (RRF_K + rank)
            entry["retrieval_stage"] = "lexical"
            entry.setdefault("vector_rank", 0)
            entry.setdefault("vector_score", 0.0)
            entry.setdefault("combined_score", 0.0)

        for rank, fact in enumerate(vector_facts, start=1):
            fact_id = str(fact.get("id"))
            entry = merged.get(fact_id)
            if entry is None:
                entry = fact
                merged[fact_id] = entry
            entry["vector_rank"] = rank
            entry["vector_score"] = float(fact.get("vector_score", 0.0))
            entry["retrieval_stage"] = "hybrid" if entry.get("fts_rank") else "vector"
            entry.setdefault("fts_rank", 0)
            entry.setdefault("fts_score", 0.0)
            entry.setdefault("combined_score", 0.0)

        normalized_key = self._normalize_text(key)
        for fact in merged.values():
            exact_key_boost = 4.0 if normalized_key and self._normalize_text(fact.get("key", "")) == normalized_key else 0.0
            fts_rank = int(fact.get("fts_rank", 0) or 0)
            vector_rank = int(fact.get("vector_rank", 0) or 0)
            fts_component = self._rank_fusion_score(fts_rank) if fts_rank else 0.0
            vector_component = self._rank_fusion_score(vector_rank) if vector_rank else 0.0
            importance_component = self._bounded_int(fact.get("importance", 0), 0, 100, 0) / 100.0
            confidence_component = self._bounded_int(fact.get("confidence", 0), 0, 100, 0) / 100.0
            scope = self._normalize_text((fact.get("metadata") or {}).get("scope", ""))
            scope_component = 0.25 if scope == "global" else (0.1 if scope else 0.0)
            fact["combined_score"] = round(
                exact_key_boost + fts_component + vector_component + importance_component + confidence_component + scope_component,
                6,
            )

        return self._rerank_read_candidates(
            list(merged.values()),
            key=key,
            query_text=query_text,
            helpful_for_terms=helpful_for_terms or [],
            limit=limit,
        )

    def _rerank_read_candidates(
        self,
        facts: List[Dict[str, Any]],
        *,
        key: Any,
        query_text: str,
        helpful_for_terms: List[str],
        limit: int,
    ) -> List[Dict[str, Any]]:
        query_tokens = set(re.findall(r"[a-z0-9]+", self._normalize_text(query_text)))
        helpful_tokens = set()
        for term in helpful_for_terms:
            helpful_tokens.update(re.findall(r"[a-z0-9]+", self._normalize_text(term)))
        normalized_key = self._normalize_text(key)

        for fact in facts:
            metadata = fact.get("metadata") or {}
            fact_key = self._normalize_text(fact.get("key", ""))
            fact_tokens = set(re.findall(r"[a-z0-9]+", self._normalize_text(
                " ".join([
                    str(fact.get("key", "")),
                    str(fact.get("class", "")),
                    self._stringify_fact_value(fact.get("value")),
                    str(fact.get("evidence", "")),
                    " ".join(self._listify(metadata.get("helpful_for"))),
                    " ".join(self._listify(metadata.get("tags"))),
                ])
            )))
            fact_helpful = set(re.findall(r"[a-z0-9]+", self._normalize_text(" ".join(self._listify(metadata.get("helpful_for"))))))
            fact_tags = set(re.findall(r"[a-z0-9]+", self._normalize_text(" ".join(self._listify(metadata.get("tags"))))))
            summary = self._conflict_summary_for_fact(str(fact.get("id", "")))
            fact.update(summary)

            exact_key = 30.0 if normalized_key and fact_key == normalized_key else 0.0
            token_overlap = float(len(query_tokens & fact_tokens) * 3)
            helpful_overlap = float(len((query_tokens | helpful_tokens) & (fact_helpful | fact_tags)) * 4)
            fts_rank = int(fact.get("fts_rank", 0) or 0)
            vector_rank = int(fact.get("vector_rank", 0) or 0)
            fts_score = self._rank_fusion_score(fts_rank) if fts_rank else 0.0
            vector_score = self._rank_fusion_score(vector_rank) if vector_rank else 0.0
            vector_similarity = float(fact.get("vector_score", 0.0) or 0.0) * 12.0
            importance = self._bounded_int(fact.get("importance", 0), 0, 100, 0) / 2.0
            confidence = self._bounded_int(fact.get("confidence", 0), 0, 100, 0) / 2.5
            scope = self._normalize_text(metadata.get("scope", ""))
            scope_boost = 3.0 if scope == "global" else (5.0 if scope else 0.0)
            recency_boost = self._recency_boost(fact.get("updated_at") or fact.get("created_at"))
            conflict_penalty = float(summary["open_conflict_count"] * 18)
            archived_penalty = 25.0 if self._coerce_bool(fact.get("archived")) else 0.0

            rerank_features = {
                "exact_key": exact_key,
                "token_overlap": token_overlap,
                "helpful_overlap": helpful_overlap,
                "fts_score": round(fts_score, 6),
                "vector_score": round(vector_score + vector_similarity, 6),
                "importance": round(importance, 6),
                "confidence": round(confidence, 6),
                "scope": scope_boost,
                "recency": recency_boost,
                "conflict_penalty": conflict_penalty,
                "archived_penalty": archived_penalty,
            }
            fact["rerank_features"] = rerank_features
            fact["rerank_score"] = round(
                sum(value for name, value in rerank_features.items() if not name.endswith("penalty"))
                - conflict_penalty
                - archived_penalty,
                6,
            )

        ranked = sorted(
            facts,
            key=lambda item: (
                item.get("rerank_score", 0.0),
                item.get("combined_score", 0.0),
                int(item.get("importance", 0)),
                int(item.get("confidence", 0)),
                -(int(item.get("fts_rank", 0)) or 9999),
                -(int(item.get("vector_rank", 0)) or 9999),
                item.get("id", ""),
            ),
            reverse=True,
        )
        return ranked[:limit]

    def _postprocess_read_facts(self, facts: List[Dict[str, Any]], *, include_versions: bool, include_conflicts: bool) -> None:
        for fact in facts:
            fact.pop("embedding_blob", None)
            fact.pop("vector_model", None)
            fact.pop("vector_dimensions", None)
            fact.pop("fts_bm25", None)
            fact_id = str(fact.get("id", ""))
            summary = self._conflict_summary_for_fact(fact_id)
            fact.update(summary)
            if include_versions:
                fact["versions"] = self._fetch_fact_versions(fact_id)
            if include_conflicts:
                fact["conflicts"] = self._fetch_fact_conflicts(fact_id)

    def _recency_boost(self, timestamp: Any) -> float:
        if not timestamp:
            return 0.0
        try:
            text = str(timestamp).replace("Z", "+00:00")
            parsed = datetime.fromisoformat(text)
            if parsed.tzinfo is None:
                parsed = parsed.replace(tzinfo=timezone.utc)
            age_days = max(0.0, (datetime.now(timezone.utc) - parsed.astimezone(timezone.utc)).total_seconds() / 86400.0)
            if age_days <= 7:
                return 4.0
            if age_days <= 30:
                return 2.0
            if age_days <= 120:
                return 1.0
        except (TypeError, ValueError):
            return 0.0
        return 0.0

    @staticmethod
    def _rank_fusion_score(rank: int) -> float:
        if rank <= 0:
            return 0.0
        return RRF_SCALE / (RRF_K + float(rank))

    def _metadata_dict(self, value: Any) -> Dict[str, Any]:
        return dict(value) if isinstance(value, dict) else {}

    def _fact_identity(self, fact: Dict[str, Any]) -> tuple[str, str, str, str, str]:
        metadata = self._metadata_dict(fact.get("metadata"))
        return (
            str(fact["key"]),
            str(fact["class"]),
            str(metadata.get("scope", "global")),
            str(metadata.get("entity_id", "")),
            str(metadata.get("source_system", "")),
        )

    def _sanitize_fts_query(self, query: Any) -> str:
        if not query:
            return ""
        raw = str(query)
        parts: List[str] = []
        cursor = 0

        for match in re.finditer(r'"([^"]+)"', raw):
            prefix = raw[cursor:match.start()]
            parts.extend(re.findall(r"[A-Za-z0-9_]+", prefix))

            phrase_terms = re.findall(r"[A-Za-z0-9_]+", match.group(1))
            if phrase_terms:
                parts.append('"' + " ".join(phrase_terms) + '"')
            cursor = match.end()

        parts.extend(re.findall(r"[A-Za-z0-9_]+", raw[cursor:]))
        return " ".join(parts)

    def _schema_version(self) -> int:
        row = self.conn.execute(
            "SELECT value FROM schema_meta WHERE key = 'schema_version' LIMIT 1"
        ).fetchone()
        try:
            return int(row["value"]) if row else 0
        except (TypeError, ValueError, KeyError):
            return 0

    def _set_schema_version(self, version: int) -> None:
        self.conn.execute(
            """
            INSERT INTO schema_meta (key, value)
            VALUES ('schema_version', ?)
            ON CONFLICT(key) DO UPDATE SET value = excluded.value
            """,
            (int(version),),
        )

    def close(self):
        self.conn.close()
    
    # ---------------------------------------------------
    #Sometimes, due to unexpected file system interruptions, an index might become slightly corrupted or drift. Call this to rebuild:
    #-----------------------------------------------------

    def rebuild_fts(self):
        self.conn.execute("DELETE FROM memory_fts")
        self.conn.execute(
            """INSERT INTO memory_fts(fact_id, content, key, class, metadata)
               SELECT id, CAST(value AS TEXT), key, class, metadata
               FROM memory_facts
               WHERE archived = 0"""
        )
        self.conn.commit()

# ---------------------------------------------------------
# CLI INTERFACE
# ---------------------------------------------------------
def _load_payload(argv: List[str]) -> Dict[str, Any]:
    """Load JSON payload from argv, stdin, or @file to avoid shell quoting issues."""
    if len(argv) <= 2:
        return {}

    raw = argv[2]
    if raw == "-":
        raw = sys.stdin.read()
    elif raw.startswith("@"):
        raw = Path(raw[1:]).read_text(encoding="utf-8")

    return json.loads(raw)

def main():
    if len(sys.argv) < 2:
        print(json.dumps({"status": "error", "message": "Usage: memory_tool.py <init|write|read|graph|cleanup|rebuild_vectors> [json_payload|-|@payload.json]"}))
        sys.exit(1)

    action = sys.argv[1]
    brain = None

    try:
        payload = _load_payload(sys.argv)
        if action == "init":
            brain = MemoryBrain()
            print(json.dumps({"status": "success", "message": "Schema initialized"}))
        elif action == "write":
            brain = MemoryBrain()
            print(json.dumps(brain.write(payload)))
        elif action == "read":
            brain = MemoryBrain()
            print(json.dumps(brain.read(payload)))
        elif action == "graph":
            brain = MemoryBrain()
            print(json.dumps(brain.graph(payload)))
        elif action == "cleanup":
            brain = MemoryBrain()
            print(json.dumps(brain.cleanup()))
        elif action == "rebuild_vectors":
            brain = MemoryBrain()
            print(json.dumps(brain.rebuild_vectors(payload.get("limit"))))
        else:
            print(json.dumps({"status": "error", "message": f"Unknown action: {action}"}))
            sys.exit(1)
    except (json.JSONDecodeError, OSError) as e:
        print(json.dumps({"status": "error", "message": f"Invalid payload: {e}"}))
        sys.exit(1)
    except Exception as e:
        print(json.dumps({"status": "error", "message": str(e)}))
        sys.exit(1)
    finally:
        if brain is not None:
            brain.close()

if __name__ == "__main__":
    main()
