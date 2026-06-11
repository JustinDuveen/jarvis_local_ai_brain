# SQLITE BRAIN MEMORY LAYER
## Purpose
Store long-term agent memory in a local SQLite database using:
- raw event storage
- JSON key/value facts
- full-text search
- graph-style relationships
- optional vector embeddings later

The memory system must preserve original context while also extracting concise, useful facts.

---
# CORE MEMORY PRINCIPLE
Never store only summaries.
Always store:
1. Original event
2. Extracted fact
3. Metadata
4. Relationships
5. Retrieval hints

This prevents future agents from being trapped by bad early summarization.

---
# MEMORY TYPES
Use these classes:
```yaml
classes:
  - user_preference
  - business_fact
  - product_fact
  - technical_decision
  - workflow_rule
  - pricing_fact
  - customer_insight
  - sales_strategy
  - research_finding
  - task_state
  - warning
  - constraint
  - reusable_prompt
```

---
# REQUIRED MEMORY FIELDS
Every saved fact must include:
```json
{
  "key": "",
  "value": {},
  "class": "",
  "timestamp": "",
  "source": "",
  "confidence": 0,
  "importance": 0,
  "related_to": [],
  "depends_on": [],
  "helpful_for": [],
  "tags": [],
  "evidence": ""
}
```

---
# RELATION TYPES
Use these graph relations:
```yaml
relations:
  - related_to
  - depends_on
  - helpful_for
  - contradicts
  - supersedes
  - derived_from
  - belongs_to
  - blocks
  - enables
  - example_of
```

---
# RETRIEVAL POLICY
Use the `memory_tool.py read` action for all retrieval. Do not run raw SQL against the database.

Hybrid retrieval combines:
1. Exact key filtering
2. Keyword search via FTS5
3. Class filtering
4. Metadata filtering via JSON fields
5. Ranked return by importance and confidence

Important: `query`, `class`, `helpful_for`, `min_confidence`, and `min_importance` are combined as AND filters. Starting with too many filters can return zero results even when relevant memory exists.

For broader single-pass retrieval, `read` also accepts these plural OR-friendly fields:
- `classes`
- `scopes`
- `query_any`
- `helpful_for_any`

Use plural fields to express a wider candidate set in one tool call, then rerank locally.

Vector-aware retrieval is also supported:
- `vector_query`
- `vector_limit`
- `vector_model`

The tool stores local vectors in `memory_vectors` and merges lexical plus vector candidates before ranking.
When `sqlite-vec` and `sentence-transformers` are available, the default semantic model is `all-MiniLM-L6-v2`.

Vector backend controls:
- `MEMORY_VECTOR_BACKEND=auto`: use `sqlite-vec` + MiniLM when available, otherwise use hash vectors
- `MEMORY_VECTOR_BACKEND=hash`: force deterministic hash-vector fallback
- `MEMORY_VECTOR_BACKEND=sqlite_vec`: require `sqlite-vec` + MiniLM and fail loudly if unavailable
- `MEMORY_EMBEDDING_MODEL=all-MiniLM-L6-v2`: default local embedding model
- `MEMORY_EMBEDDING_CACHE_DIR=.model_cache/sentence-transformers`: optional project-local model cache override

Retrieve in this practical order:
1. Exact key match if the key is known
2. Class-only scan for likely classes, especially `pricing_fact`, `product_fact`, and `business_fact`
3. Class + `helpful_for` filter
4. Short FTS keyword query with 1-3 strong terms
5. Broader fallback without `helpful_for`
6. Related graph expansion if an entity id is available

Avoid broad FTS queries combined with strict metadata filters on the first pass.

---
# MEMORY WRITE POLICY
Only save information that is:
- likely useful later
- stable enough to matter
- tied to a project, product, user preference, workflow, or decision

Do not save:
- random chatter
- temporary mood
- duplicate facts
- unverified assumptions as facts

If uncertain, save as `research_finding` or `task_state`, not as a permanent fact.

---
# CONFIDENCE RULES
- `95-100`: directly stated by user or official source
- `80-94`: strongly supported by evidence
- `60-79`: inferred but plausible
- `40-59`: weak or incomplete
- `0-39`: do not use without verification

---
# IMPORTANCE RULES
- `90-100`: critical business/product identity
- `70-89`: frequently useful operating context
- `50-69`: useful but situational
- `30-49`: low priority
- `0-29`: archive candidate

---
# DECAY RULES
Use decay to avoid stale memory.
- `fast`: pricing, market news, API limits -> `recheck_after_days: 30`
- `medium`: workflows, customer segments, positioning -> `recheck_after_days: 90`
- `slow`: product philosophy, founder preferences, architecture decisions -> `recheck_after_days: 365`
- `none`: permanent project history, source records -> `no decay`

---
# CURRENT SQLITE SCHEMA

This section describes the active schema implemented by `memory_tool.py`. The current implementation includes schema v2 reliability tables for fact versions and conflict tracking.
```sql
-- 1. Raw memory events
CREATE TABLE IF NOT EXISTS memory_events (
  id TEXT PRIMARY KEY,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  source TEXT,
  event_type TEXT,
  content TEXT NOT NULL,
  metadata JSON,
  importance INTEGER DEFAULT 50,
  confidence INTEGER DEFAULT 70,
  ttl_days INTEGER,
  archived INTEGER DEFAULT 0
);

-- 2. Extracted key/value facts
CREATE TABLE IF NOT EXISTS memory_facts (
  id TEXT PRIMARY KEY,
  event_id TEXT,
  key TEXT NOT NULL,
  value JSON NOT NULL,
  class TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  confidence INTEGER DEFAULT 70,
  importance INTEGER DEFAULT 50,
  metadata JSON,
  ttl_days INTEGER,
  archived INTEGER DEFAULT 0,
  FOREIGN KEY(event_id) REFERENCES memory_events(id)
);

-- 3. Graph relationships
CREATE TABLE IF NOT EXISTS memory_links (
  id TEXT PRIMARY KEY,
  from_id TEXT NOT NULL,
  to_id TEXT NOT NULL,
  relation TEXT NOT NULL,
  strength INTEGER DEFAULT 50,
  created_at TEXT NOT NULL,
  metadata JSON
);

-- 4. Vector memory (local semantic recall)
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

-- 5. Full-text search (syncs with memory_facts)
CREATE VIRTUAL TABLE IF NOT EXISTS memory_fts USING fts5(
  fact_id UNINDEXED,
  content,
  key,
  class,
  metadata
);

-- 6. Fact version history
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

-- 7. Persistent conflict records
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

-- FTS Sync Triggers
CREATE TRIGGER IF NOT EXISTS fts_insert AFTER INSERT ON memory_facts BEGIN
  INSERT INTO memory_fts(fact_id, content, key, class, metadata)
  VALUES (NEW.id, json(NEW.value), NEW.key, NEW.class, json(NEW.metadata));
END;

CREATE TRIGGER IF NOT EXISTS fts_update AFTER UPDATE ON memory_facts BEGIN
  DELETE FROM memory_fts WHERE fact_id = OLD.id;
  INSERT INTO memory_fts(fact_id, content, key, class, metadata)
  VALUES (NEW.id, json(NEW.value), NEW.key, NEW.class, json(NEW.metadata));
END;

CREATE TRIGGER IF NOT EXISTS fts_delete AFTER DELETE ON memory_facts BEGIN
  DELETE FROM memory_fts WHERE fact_id = OLD.id;
END;

-- Performance Indexes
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
CREATE INDEX IF NOT EXISTS idx_fact_versions_fact
  ON memory_fact_versions(fact_id, version_number);
CREATE INDEX IF NOT EXISTS idx_conflicts_status
  ON memory_conflicts(status, created_at);
```

The canonical/current tables are `memory_events`, `memory_facts`, `memory_links`, `memory_fts`, and `memory_vectors`. The active schema v2 reliability tables are `memory_fact_versions` and `memory_conflicts`.

---
# VECTOR BACKEND
The current implementation supports:
1. canonical vector records through `memory_vectors`
2. `sqlite-vec` KNN search through `memory_vec_index`
3. deterministic hash-vector fallback when semantic dependencies are unavailable

Keep future upgrades in this order:
1. benchmark `all-MiniLM-L6-v2` against project-specific memory queries
2. add a stronger local reranker
3. evaluate `vec1` only if `sqlite-vec` performance is insufficient

Do not replace the current canonical tables.
Start with:
- clean events
- clean facts
- clean metadata
- clean links
- bounded vector candidates

Embeddings are an enhancement, not the brain.

**Strong recommendation:** SQLite + JSON + FTS5 first, MiniLM/sqlite-vec candidates second, reranking third.
This keeps the brain reliable before adding more semantic sophistication.

---
# QUICK AGENT USAGE NOTES
1. **Writing:** Use `memory_tool.py write`. The tool inserts into `memory_events`, derives `memory_facts`, validates payloads, prevents duplicates, and preserves FTS synchronization.
2. **Reading:** Use `memory_tool.py read`. Do not run raw SQL queries against the `.db` file.
3. **Graph Traversal:** Use `memory_tool.py graph` with an entity id.
4. **Cleanup:** Use `memory_tool.py cleanup`.
5. **Vector backfill:** Use `memory_tool.py rebuild_vectors` after installing or changing the embedding backend.
6. **IDs:** Let `memory_tool.py` generate ids unless a stable id is intentionally required. The tool uses `uuid7()` when available and falls back to `uuid4()`.

This setup is local-first, zero-infra, and fully compatible with Codex Desktop. Semantic search uses `sqlite-vec` as a retrieval accelerator while `memory_facts` remains the canonical source of truth.

####
HOW TO USE THE AGENT memory_tool.py: which is in: C:\Users\justi\Documents\Codex\Projects\ReplyReady\skills\sqlite_proj_memory_skill as follows:

Legacy examples in this block are deprecated. Use the AUTHORITATIVE CODEX DESKTOP CLI USAGE section below.

C:\Users\justi\Documents\Codex\Projects\ReplyReady\skills\sqlite_proj_memory_skill

🔧 How Codex Desktop Should Use It
Action
CLI Call
Purpose
init
python memory_tool.py init
Creates schema, triggers, indexes on first run
write
python memory_tool.py write '{"event": {...}, "facts": [...]}'
Stores event + facts + links. Enforces confidence/importance, prevents duplicates
read
python memory_tool.py read '{"class": "product_fact", "helpful_for": "pricing", "limit": 5}'
Hybrid retrieval: FTS + JSON filters + ranked by importance/confidence
graph
python memory_tool.py graph '{"entity_id": "uuid...", "depth": 2}'
Expands memory_links to find related concepts
cleanup
python memory_tool.py cleanup
Archives facts past their ttl_days decay window

---
# AUTHORITATIVE CODEX DESKTOP CLI USAGE

This section supersedes the legacy CLI examples above. Prefer stdin mode for JSON payloads, especially on Windows/PowerShell. It avoids shell quoting and `$` expansion issues.

Tool path:
`C:\Users\justi\Documents\Codex\Projects\ReplyReady\skills\sqlite_proj_memory_skill\memory_tool.py`

| Action | Preferred CLI call | Purpose |
| --- | --- | --- |
| `init` | `python .\skills\sqlite_proj_memory_skill\memory_tool.py init` | Creates schema, triggers, and indexes on first run |
| `write` | `'<JSON_PAYLOAD>' \| python .\skills\sqlite_proj_memory_skill\memory_tool.py write -` | Stores event + facts + links; enforces validation; prevents duplicates |
| `read` | `'<JSON_PAYLOAD>' \| python .\skills\sqlite_proj_memory_skill\memory_tool.py read -` | Hybrid retrieval through the approved tool |
| `graph` | `'<JSON_PAYLOAD>' \| python .\skills\sqlite_proj_memory_skill\memory_tool.py graph -` | Expands `memory_links` to find related concepts |
| `cleanup` | `python .\skills\sqlite_proj_memory_skill\memory_tool.py cleanup` | Archives facts past their `ttl_days` decay window |
| `rebuild_vectors` | `'<JSON_PAYLOAD>' \| python .\skills\sqlite_proj_memory_skill\memory_tool.py rebuild_vectors -` | Rebuilds local vector rows and the `sqlite-vec` KNN index |

Examples:

```powershell
'{"class":"pricing_fact","limit":20}' | python .\skills\sqlite_proj_memory_skill\memory_tool.py read -
```

```powershell
'{"query":"Starter Growth setup","class":"pricing_fact","limit":10}' | python .\skills\sqlite_proj_memory_skill\memory_tool.py read -
```

```powershell
'{"class":"product_fact","limit":20}' | python .\skills\sqlite_proj_memory_skill\memory_tool.py read -
```

Recommended service/pricing retrieval sequence:

1. `{"class":"pricing_fact","limit":20}`
2. `{"class":"product_fact","limit":20}`
3. `{"class":"business_fact","limit":20}`
4. `{"query":"Starter Growth setup","class":"pricing_fact","limit":10}`
5. `{"query":"services pricing","limit":20}`

Avoid this as a first query because it may over-filter:

```powershell
'{"query":"services prices pricing plans packages","class":"business_fact","helpful_for":"pricing","limit":10}' | python .\skills\sqlite_proj_memory_skill\memory_tool.py read -
```

```powershell
'{"vector_query":"local memory search","classes":["technical_decision","workflow_rule"],"scopes":["replyready","global"],"vector_limit":10,"limit":10}' | python .\skills\sqlite_proj_memory_skill\memory_tool.py read -
```

```powershell
'{"limit":500}' | python .\skills\sqlite_proj_memory_skill\memory_tool.py rebuild_vectors -
```
