# AI Jarvis Local Memory Architecture

## Goal
Build a **local, low-cost memory system** that is:

- simple to run
- easy to inspect
- cheap to operate
- good at exact recall and fuzzy recall
- resilient without a separate vector database service

## Design Principle
Use a **3-layer memory stack**:

1. **SQLite canonical memory**
2. **Local vector recall inside SQLite**
3. **Local reranker and LLM curator**

The rule is simple:

- storage stays deterministic
- recall gets semantic help
- ranking stays cheap
- judgment stays with the model only when needed

## Layer 1: Canonical SQLite Memory

This is the source of truth.

### Tables
- `memory_events`
- `memory_facts`
- `memory_links`
- `memory_fts`

### Responsibilities
- store raw events
- store normalized facts
- preserve metadata and relationships
- provide exact lookup and keyword search
- keep retrieval auditable

### Existing behavior
- `memory_tool.py write` persists events, facts and links
- `memory_tool.py read` returns filtered facts
- `memory_tool.py graph` expands relationships

## Layer 2: Local Vector Recall

This layer improves fuzzy retrieval without introducing a separate vector service.

### Recommended implementation
- use `sqlite-vec` or SQLite `vec1`
- keep vectors in a local SQLite table keyed to `memory_facts.id`
- generate embeddings locally or via a controlled embedding provider
- use the official Python wrapper on Windows where possible to reduce extension-loading friction

### New table
```sql
CREATE TABLE IF NOT EXISTS memory_vectors (
  fact_id TEXT PRIMARY KEY,
  embedding BLOB NOT NULL,
  model TEXT NOT NULL,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  FOREIGN KEY(fact_id) REFERENCES memory_facts(id)
);
```

### Responsibilities
- store embeddings for facts or chunks
- support semantic nearest-neighbor retrieval
- return a candidate set, not the final answer
- avoid embedding everything; prefer stable, reusable facts

### Query rule
- vector search is a **candidate generator**
- it does not replace FTS5 or metadata filters
- exact key matches always win

## Layer 3: Local Reranker and LLM Curator

This layer makes the system intelligent without using the LLM as the default scorer.

### Responsibilities
- rerank candidate facts from Layer 1 and Layer 2
- resolve ambiguity
- identify contradictions
- choose what should be written back as durable memory
- summarize the final answer
- use a local cross-encoder or lightweight scorer for routine reranking
- reserve the LLM for contradiction resolution, synthesis and final narrative output

### Important rule
The LLM should **not** be the first retrieval layer.

Why:
- too expensive for broad search
- harder to debug
- less deterministic than SQLite
- slower than a local reranker for every read

## Read Path

### Step 1
Try exact key or metadata-based retrieval via `memory_tool.py read`.

### Step 2
Use FTS5 + plural filters for broad candidate recall.

### Step 3
If recall is weak, query the vector table locally and merge candidates.

### Step 4
Send the merged candidate set to the local reranker first, then escalate only hard conflicts or final synthesis to the LLM.

### Step 5
Import only the top facts into task memory.

## Write Path

### Step 1
Write the event and facts through `memory_tool.py write`.

### Step 2
Derive embeddings only for stable facts that are likely reusable.

### Step 3
Insert or update `memory_vectors` for those facts.

### Step 4
Keep graph links and metadata in sync.

## Retrieval Policy

Use this order:

1. exact key
2. class and scope filters
3. FTS5 keyword search
4. vector search fallback
5. LLM rerank

Avoid sending the LLM raw memory tables.
Always give it a bounded candidate set.

## API Changes Needed

### `memory_tool.py read`
Add plural fields:
- `classes`
- `scopes`
- `query_any`
- `helpful_for_any`

Optional future fields:
- `vector_query`
- `vector_model`
- `vector_limit`

### `codex_engine.py`
Change the read flow to:
- build one broad read request
- merge FTS and vector candidates
- rerank locally with task tokens and model judgment

## Implementation Plan

### Phase 1: Keep canonical memory stable
- preserve current events, facts and links
- keep `memory_tool.py read/write/graph` working
- add regression tests around read filters

### Phase 2: Add vector storage
- create `memory_vectors`
- choose `sqlite-vec` as the default local vector layer
- store embeddings for high-value facts only
- avoid embedding low-confidence or fast-decay facts

### Phase 3: Add vector retrieval
- expose a vector search path in `memory_tool.py read`
- merge vector hits with FTS hits
- preserve `limit` and ranking rules
- use weighted merge or RRF rather than naive score mixing

### Phase 4: Add LLM reranking
- rerank only the merged top candidates
- keep the reranker bounded and structured
- use the LLM only for contradiction resolution and final synthesis

## Concrete Implementation Plan

### 1. `memory_vectors` schema

Add a new table in `memory_tool.py` alongside the existing fact tables.

```sql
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

CREATE INDEX IF NOT EXISTS idx_memory_vectors_model ON memory_vectors(model);
CREATE INDEX IF NOT EXISTS idx_memory_vectors_archived ON memory_vectors(archived, updated_at);
```

#### Why this shape
- `fact_id` keeps the vector tied to one canonical fact
- `content_hash` prevents useless re-embedding
- `model` lets you rotate embedding models later
- `archived` keeps the table aligned with fact lifecycle
- `dimensions` makes vector compatibility explicit

### 2. Embedding writeback

Do not embed every fact.

#### Embed only when all conditions are met
- `importance >= 70`
- `confidence >= 70`
- class is stable, for example:
  - `technical_decision`
  - `workflow_rule`
  - `business_fact`
  - `product_fact`
  - `constraint`
- `decay` is not `fast`
- the fact value is not trivial or duplicate

#### Writeback flow
1. `memory_tool.py write` persists the event and fact.
2. Compute a canonical text payload from `key`, `value`, `class`, `helpful_for`, `tags`, `scope`.
3. Hash the canonical text.
4. If the hash already exists for the fact, skip re-embedding.
5. Generate the embedding in a background path.
6. Upsert the vector row.

#### Failure policy
- if embedding fails, keep the fact write successful
- log the failure
- retry later in a backfill job

### 3. Vector read path

Add vector-aware retrieval to `memory_tool.py read`, but keep it bounded.

#### Read inputs
- existing filters: `key`, `query`, `class`, `helpful_for`, `scope`, `entity_id`, `source_system`
- plural filters: `classes`, `scopes`, `query_any`, `helpful_for_any`
- vector inputs:
  - `vector_query`
  - `vector_limit`
  - optional `vector_model`

#### Read flow
1. Apply exact-key and metadata filters first.
2. Run FTS5 retrieval for lexical candidates.
3. If `vector_query` is present, run vector search against `memory_vectors`.
4. Merge candidates by `fact_id`.
5. Use Reciprocal Rank Fusion or a small weighted merge:
   - exact key boost
   - FTS rank
   - vector rank
   - importance
   - confidence
   - scope match
6. Return the top bounded set.

#### Output shape
Each candidate should include:
- `fact_id`
- `key`
- `class`
- `value`
- `metadata`
- `evidence`
- `fts_rank`
- `vector_rank`
- `combined_score`

### 4. Local reranker wiring

Use a local reranker before escalating to the LLM.

#### Suggested order
1. exact key match boost
2. rule-based scoring
3. local cross-encoder rerank
4. LLM only for contradiction resolution or final synthesis

#### Reranker inputs
- merged candidate facts
- task text
- context text
- imported memory summary

#### Reranker output
- ordered candidate list
- selected top facts
- contradiction flags
- explanation fields for debugging

#### Scoring features
- lexical overlap with task
- semantic vector rank
- FTS rank
- confidence
- importance
- scope match
- helpful_for match
- recency / decay
- exact key match

#### Wiring in `codex_engine.py`
1. Request a single broad read from `memory_tool.py`.
2. Merge FTS and vector candidates.
3. Run local reranking on the merged set.
4. Import only the top few facts into `AgentMemory`.
5. Call the LLM only if:
   - there is a hard contradiction
   - the task needs synthesis
   - the local reranker confidence is low

### 5. File-level changes

- `skills/sqlite_proj_memory_skill/memory_tool.py`
  - add `memory_vectors` schema
  - add vector read support
  - keep write/read/graph backward compatible
- `codex_engine/codex_engine.py`
  - stop treating the LLM as the default reranker
  - add local rerank logic
  - import fewer facts, with stronger selection
- `skills/sqlite_proj_memory_skill/skill.md`
  - document the vector fields and the rerank policy

### 6. Acceptance criteria

- vector search works locally without a separate vector service
- embedding failures do not block fact writes
- read path returns bounded, merged candidates
- local reranking improves precision without increasing latency too much
- LLM usage drops to hard cases and final synthesis

### Phase 5: Tune and benchmark
- measure recall
- measure latency
- measure cost
- measure false positives
- adjust candidate limits and scoring weights

## Risks

- embedding quality may vary by domain
- over-filtering can still return zero candidates
- too much LLM involvement increases cost and latency
- vector and FTS ranking can diverge unless reranking is bounded
- Windows extension loading can be fragile if you bypass the supported Python wrapper

## Success Criteria

- no separate vector database service required
- memory remains local and inspectable
- fuzzy recall improves materially
- retrieval latency stays predictable
- writeback stays stable and auditable

## Recommended Default Stack

- **SQLite events/facts/links**
- **FTS5 for keyword recall**
- **sqlite-vec for semantic recall**
- **local reranker for routine ranking**
- **LLM for contradiction handling and final synthesis**

This is the lowest-pain architecture that still behaves like a real memory system.
