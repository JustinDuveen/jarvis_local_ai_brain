# PRD Upgrade: Local-First Memory Reliability Fixes

## Recommended Approach

Fix the memory reliability issues in four small patches, in this order. Do not refactor the engine or memory layer broadly.

## Patch 1: Engine Memory Timeout

Target: `codex_engine/codex_engine.py`

1. Add config:
   - `MEMORY_READ_TIMEOUT_SECONDS`, default `5`
   - Parse as float/int in `Config.__init__`.

2. Update `_read_memory_tool()`:
   - Pass `timeout=self.config.memory_read_timeout_seconds` to `subprocess.run(...)`.
   - Catch `subprocess.TimeoutExpired`.
   - Return:

```python
{"status": "error", "message": "memory tool read timed out", "facts": [], "count": 0}
```

   - Do not raise. Persistent memory must degrade to no imported facts.

3. Fix the async hang risk:
   - Replace:

```python
facts = await asyncio.to_thread(self._select_persistent_memory_candidates, task, context)
```

   - With direct bounded sync call:

```python
facts = self._select_persistent_memory_candidates(task, context)
```

   Reason: memory loading happens before specialist concurrency, and subprocess reads are now timeout-bounded. This removes the threadpool hang surface entirely.

4. Add/adjust tests:
   - Empty DB returns `[]` without timeout.
   - Monkeypatch `_read_memory_tool` or subprocess to simulate timeout.
   - Assert telemetry remains:
     - `memory_imported_count == 0`
     - `memory_imported_classes == []`

## Patch 2: Sanitize `query_any`

Target: `skills/sqlite_proj_memory_skill/memory_tool.py`

Change:

```python
query_any = self._normalize_string_list(payload.get("query_any"))
```

To:

```python
query_any = [
    sanitized
    for term in self._normalize_string_list(payload.get("query_any"))
    if (sanitized := self._sanitize_fts_query(term))
]
```

Also add a regression test:

```python
brain.read({
  "query_any": ['booking OR "bad', 'Cal.com (pricing):*'],
  "class": "technical_decision",
  "limit": 5
})
```

Expected: no SQLite FTS syntax error.

Optional hardening: wrap `_fetch_lexical_facts()` `sqlite3.OperationalError` from `MATCH` and return `[]` with a warning field, but sanitizing first should be enough for this patch.

## Patch 3: Docs Drift

Targets:
- `skills/sqlite_proj_memory_skill/skill.md`
- `docs/prd-memory-integrity-v2.md`

Make docs match current implementation:

1. Rename `SQLITE SCHEMA V1` to `Current SQLite Schema`.
2. Include `memory_fact_versions` and `memory_conflicts`.
3. Mark Memory Integrity V2 as implemented/current-state, not future-state.
4. Add a short note:
   - `memory_events`, `memory_facts`, `memory_links`, `memory_fts`, `memory_vectors` are canonical/current.
   - `memory_fact_versions` and `memory_conflicts` are active schema v2 reliability tables.

## Patch 4: Ingestion Chunking Upgrade

Target: `ingestion_pipeline/chunking.py`

Keep this separate from the reliability fixes.

1. Replace pure character slicing with hierarchy-aware chunking:
   - Prefer Markdown headings.
   - Then paragraphs.
   - Then sentence boundaries.
   - Only hard-split as final fallback.

2. Add optional overlap:
   - `overlap_chars=150` default.
   - Use only between large chunks, not tiny chunks.

3. Preserve deterministic IDs but bump:
   - `EXTRACTOR_VERSION = "enterprise-ingestion-v0.2"`
   This is important because improved chunking will change chunk hashes.

4. Add tests:
   - Markdown headings preserve section grouping.
   - Long paragraph hard-splits only when required.
   - Same input produces same source/chunk IDs.
   - Prompt-injection quarantine behavior still wins before memory write.

## Validation Checklist

Run in this order:

```bash
python3 -m compileall skills/sqlite_proj_memory_skill ingestion_pipeline memory_eval codex_engine tests
MEMORY_VECTOR_BACKEND=hash python3 -m unittest tests.test_memory_tool_tempdb tests.test_enterprise_ingestion_pipeline tests.test_memory_eval_harness tests.test_memory_vector_regression
MEMORY_VECTOR_BACKEND=hash python3 -m unittest tests.test_codex_engine_memory_bridge
python3 memory_eval/evaluate_memory.py --backend hash
```

If `sqlite_vec` is installed locally:

```bash
python3 memory_eval/evaluate_memory.py --backend sqlite_vec
```

## Priority

Do patches 1 and 2 first. They are correctness and reliability fixes. Patch 3 prevents future agent mistakes. Patch 4 is a quality upgrade and should not be mixed into the timeout/FTS fix.
