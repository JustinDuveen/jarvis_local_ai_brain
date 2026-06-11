# Memory Integrity V2 PRD

## Summary

ReplyReady's SQLite memory layer preserves raw events, extracted facts, links, FTS, vectors, graph relations, fact versions and persistent conflict records. V2 is implemented as the current integrity layer and should be maintained as the baseline contract:

- **Automatic contradiction handling:** detect conflicting facts, preserve evidence and resolve only when deterministic rules are strong enough.
- **Formal fact versioning:** keep `memory_facts` as the current canonical view while recording every canonical state change.
- **Lightweight local reranking:** add an explainable reranker after lexical/vector retrieval so final ordering is not just raw score fusion.

## Current State

- `memory_tool.py` detects scoped duplicate facts and records canonical updates in `memory_fact_versions`.
- Higher-confidence value changes create resolved `supersedes` records in `memory_conflicts`.
- Lower-confidence high-confidence contradictions are preserved as archived evidence and surfaced as open `contradicts` records.
- Explicit `contradicts` and `supersedes` links create persistent conflict records.
- Retrieval uses exact filters, FTS5, vector recall, importance, confidence, conflict penalties and local reranking.
- `codex_engine.py` imports bounded persistent memory and surfaces open persistent contradictions to validation.

## Goals

- Preserve all incoming evidence without silently losing prior fact states.
- Keep the current read/write CLI contract stable.
- Resolve obvious supersession automatically.
- Keep unresolved high-confidence contradictions visible to validators and orchestrators.
- Keep all logic local-first with SQLite, FTS5 and optional local vectors.
- Make reranking deterministic, cheap and explainable.
- Keep documentation aligned with the implemented schema v2 contract.

## Non-Goals

- No external database service.
- No paid model dependency.
- No LLM-based conflict resolution inside `memory_tool.py`.
- No replacement of canonical `memory_events`, `memory_facts`, `memory_links`, `memory_vectors`, `memory_fts`, `memory_fact_versions` or `memory_conflicts`.

## Functional Requirements

### Automatic Contradiction Handling

The write path must detect conflicts when an incoming fact shares scoped identity with an existing fact and the normalized values differ.

Scoped identity remains:

- `key`
- `class`
- `metadata.scope`, default `global`
- `metadata.entity_id`, default empty
- `metadata.source_system`, default empty

Resolution policy:

- If values match, treat the write as normal dedupe/update.
- If incoming confidence is greater than or equal to existing confidence, update the canonical fact and record a resolved `supersedes` conflict.
- If both facts are high confidence and disagree but incoming confidence is lower, preserve the incoming fact as archived evidence and create an open `contradicts` conflict.
- If incoming confidence is low, keep the existing canonical fact and skip the update.
- Explicit `contradicts` and `supersedes` links must create conflict records even when facts do not share scoped identity.

### Formal Fact Versioning

Add `memory_fact_versions` as an append-only history table.

Every canonical insert creates version `1`.
Every canonical update creates version `n + 1`.
Every supersede/archive operation creates a version row with the change type.
V1 databases must backfill one version row per existing fact during migration.

### Lightweight Reranking

Add a final local reranker after filtering, lexical recall and vector recall.

The reranker must produce:

- `rerank_score`
- `rerank_features`
- `retrieval_stage`

Signals:

- exact key match
- FTS rank
- vector rank and vector score
- importance
- confidence
- scope match
- helpful_for/tag overlap
- recency
- unresolved conflict penalty

## Schema Additions

```sql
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
```

## Read API Additions

Optional flags:

- `include_versions`
- `include_conflicts`
- `include_superseded`

Default behavior:

- Exclude archived facts.
- Include `conflict_status` and `open_conflict_count` summary fields.
- Penalize open-conflict facts in reranking.
- Return versions and conflict records only when explicitly requested.

## Engine Integration

- Imported memory summaries should show open conflicts.
- Validator consistency checks should treat open persistent-memory contradictions as issues.
- Writeback remains conservative and uses the memory tool's deterministic conflict handling.

## Acceptance Criteria

- Existing read/write CLI calls keep working.
- Updating a same-identity fact creates a new version row.
- Existing V1 facts receive a backfilled version row.
- Lower-confidence high-confidence contradictions create open conflict records instead of silently replacing canonical truth.
- Higher-confidence contradictory writes supersede the prior canonical value and record a resolved conflict.
- Explicit `contradicts` and `supersedes` links create corresponding conflict records.
- Default retrieval prefers active canonical facts and penalizes open conflicts.
- `include_versions` returns version history.
- `include_conflicts` returns related conflict records.
- Focused unit tests pass.

## Validation Plan

- `python -m unittest tests.test_memory_tool_tempdb`
- `python -m unittest tests.test_memory_vector_regression`
- `python -m unittest tests.test_codex_engine_memory_bridge`
- `python -m compileall skills/sqlite_proj_memory_skill codex_engine tests`
