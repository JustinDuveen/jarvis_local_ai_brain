# ReplyReady Memory Evaluation Harness Spec

## Purpose

Objectively score whether the local SQLite memory system retrieves the expected institutional facts for known ReplyReady queries.

The harness evaluates retrieval only. It does not judge answer quality and does not call OpenRouter or any external LLM.

## Scope

Evaluate `skills/sqlite_proj_memory_skill/memory_tool.py` through its `MemoryBrain.read()` contract.

Supported retrieval modes:

- `hybrid`: sends both `query` and `vector_query`
- `semantic`: sends `vector_query` only
- `lexical`: sends `query` only
- `filter`: sends filters only

## Dataset Contract

Each case must include:

```json
{
  "id": "stable_case_id",
  "query": "natural language query",
  "expected_keys": ["memory.fact.key"],
  "mode": "hybrid",
  "classes": ["product_fact", "business_fact"],
  "scopes": ["replyready", "global"],
  "limit": 5,
  "tags": ["positioning"]
}
```

Rules:

- `expected_keys` is the source of truth for scoring.
- A case can expect multiple valid facts.
- Keep queries realistic, not just exact fact keys.
- Include synonym and paraphrase cases to test semantic recall.
- Include exact keyword cases to protect FTS5 behavior.
- Include filter-only cases to protect class-only retrieval.

## Metrics

For each case:

- `hit_at_1`: at least one expected key appears in rank 1
- `hit_at_3`: at least one expected key appears in top 3
- `hit_at_k`: at least one expected key appears in the returned list
- `mrr`: reciprocal rank of first expected key
- `precision_at_k`: expected returned keys divided by returned keys
- `recall_at_k`: expected returned keys divided by expected keys

Aggregate report:

- case count
- pass rate for Hit@1, Hit@3 and Hit@K
- mean reciprocal rank
- mean precision@K
- mean recall@K
- failures with returned keys

## Pass Targets

Initial acceptable targets:

- `Hit@1 >= 0.70`
- `Hit@3 >= 0.85`
- `MRR >= 0.75`
- `Recall@K >= 0.90`

Production target:

- `Hit@1 >= 0.85`
- `Hit@3 >= 0.95`
- `MRR >= 0.88`
- `Recall@K >= 0.95`

## Commands

Hash fallback, fast and deterministic:

```powershell
python .\memory_eval\evaluate_memory.py --backend hash
```

Semantic backend:

```powershell
python .\memory_eval\evaluate_memory.py --backend sqlite_vec
```

JSON output:

```powershell
python .\memory_eval\evaluate_memory.py --backend sqlite_vec --json
```

## Interpretation

- Low `Hit@1`, high `Hit@3`: ranking issue.
- Low `Recall@K`: candidate generation issue.
- Semantic cases failing only under `hash`: expected until sqlite-vec/MiniLM is active.
- Lexical cases failing: likely FTS query, tokenizer or fact text issue.
- Filter cases failing: class/scope filtering regression.
