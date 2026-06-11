# Jarvis AI Brain

A local-first memory and orchestration system for Codex, Claude Code and other agentic development workflows.

Jarvis AI Brain gives coding agents a durable project memory, a structured multi-agent planning loop and a testable retrieval layer. The goal is simple: make AI coding assistants less forgetful, less ad hoc and easier to validate.

## What This Is

This repository combines four pieces:

- **SQLite project memory** for durable facts, decisions, constraints and workflow rules.
- **Hybrid retrieval** using exact lookup, metadata filters, FTS5 and optional local vector recall.
- **A multi-agent orchestration engine** for planner, specialist, validator and judge-style workflows.
- **An ingestion pipeline** for turning external or client-specific source material into safe, cited memory chunks.

The system is designed to stay inspectable. SQLite remains the source of truth, vector search acts as a candidate generator and LLMs are used only when judgment or synthesis is useful.

## Why It Exists

Most AI coding sessions lose important context:

- prior architecture decisions
- known project constraints
- bug-fix patterns
- prompt rules that actually worked
- client-specific product facts
- validation outcomes

Jarvis AI Brain stores those facts locally and retrieves them when they matter, without requiring a hosted vector database or opaque memory service.

## Core Principles

- **Local first:** memory lives in SQLite by default.
- **Auditable:** facts, events, links, versions and conflicts are inspectable.
- **Retrieval before reasoning:** exact and lexical recall happen before LLM synthesis.
- **Bounded context:** agents import only the most relevant facts.
- **Security conscious:** secret-like content and prompt-injection patterns are detected before memory write; sensitive personal data should be handled by policy until explicit PII redaction is added.
- **Validation driven:** retrieval quality is measured with a repeatable evaluation harness.

## Architecture

```text
User / Codex / Claude Code
        |
        v
Multi-agent engine
        |
        v
SQLite memory tool
        |
        +--> Events
        +--> Facts
        +--> Graph links
        +--> FTS5 index
        +--> Fact versions
        +--> Conflict records
        +--> Optional local vectors
```

### Memory Read Path

1. Try exact key and metadata filters.
2. Use FTS5 for keyword and phrase recall.
3. Use vector search as a fallback candidate generator when enabled.
4. Merge and rank candidates.
5. Import a bounded set of facts into the agent context.

### Memory Write Path

1. Write an event describing what happened.
2. Store normalized facts with class, confidence, importance and metadata.
3. Add graph links when facts depend on or support each other.
4. Track versions and conflicts when facts change.
5. Embed only stable, reusable facts when vector recall is enabled.

## Repository Layout

```text
.
├── AGENTS.md                         # Operating contract for Codex/Claude Code
├── architecture.md                    # Local memory architecture notes
├── codex_engine/
│   └── codex_engine.py                # Multi-agent orchestration engine
├── ingestion_pipeline/                # Source ingestion, chunking and safety checks
├── memory_eval/                       # Retrieval evaluation harness and cases
├── memory_sqlite_db/                  # Local SQLite memory database path
├── skills/
│   └── sqlite_proj_memory_skill/
│       ├── memory_tool.py             # Main SQLite memory CLI/API
│       └── skill.md                   # Skill instructions
├── docs/                              # Design docs and PRDs
├── tests/                             # Regression tests
└── requirements.txt                   # Python dependencies
```

## Requirements

- Python 3.10+
- SQLite with FTS5 support
- Optional: `sqlite-vec` for local vector search
- Optional: OpenRouter-compatible API key for the multi-agent engine

Install dependencies:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
```

On Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt
```

## Environment Setup

Create a local `.env` file for model routing if you plan to use the multi-agent engine.

```env
OPENROUTER_API_KEY=your_key_here
OPENROUTER_FALLBACK_KEY_1=
OPENROUTER_FALLBACK_KEY_2=

AGENT_DEFAULT_MODEL=your_default_model
AGENT_ORCHESTRATOR_MODEL=your_orchestrator_model
AGENT_PLANNER_MODEL=your_planner_model
AGENT_SPECIALIST_MODEL=your_specialist_model
AGENT_VALIDATOR_MODEL=your_validator_model
AGENT_JUDGE_MODEL=your_judge_model

PARALLEL_SPECIALIST_TIMEOUT_MS=15000
MAX_REVISION_LOOPS=2
ENABLE_METRICS_LOGGING=true
```

Do not commit `.env`. This repository’s `.gitignore` excludes environment files.

## Quick Start

Initialize or verify the SQLite memory database:

```bash
python skills/sqlite_proj_memory_skill/memory_tool.py init
```

Write a memory event:

```bash
python skills/sqlite_proj_memory_skill/memory_tool.py write '{
  "event": {
    "content": "Project uses SQLite as the canonical memory store.",
    "source": "manual",
    "event_type": "technical_decision",
    "confidence": 90,
    "importance": 80
  },
  "facts": [
    {
      "key": "memory.source_of_truth",
      "value": "SQLite is the canonical memory store.",
      "class": "technical_decision",
      "confidence": 90,
      "importance": 80,
      "metadata": {
        "scope": "global",
        "decay": "slow",
        "helpful_for": ["architecture", "retrieval"]
      }
    }
  ],
  "links": []
}'
```

Read from memory:

```bash
python skills/sqlite_proj_memory_skill/memory_tool.py read '{
  "query": "canonical memory store",
  "classes": ["technical_decision"],
  "limit": 5
}'
```

Inspect graph relationships:

```bash
python skills/sqlite_proj_memory_skill/memory_tool.py graph '{
  "entity_id": "memory.source_of_truth",
  "depth": 1
}'
```

## Multi-Agent Engine

The orchestration engine coordinates planning, specialist analysis, validation and judging. It is useful for tasks where multiple expert perspectives improve the result.

Run it from the repository root:

```bash
python codex_engine/codex_engine.py "Design a safe implementation plan for improving retrieval quality" --context "Use local SQLite memory, preserve existing tests, avoid exposing secrets."
```

Use the engine for complex or high-risk work:

- architecture decisions
- security-sensitive implementation
- complex debugging
- prompt and workflow design
- multi-file refactors
- product or GTM strategy

For small deterministic coding tasks, work directly instead of invoking the engine.

## Ingestion Pipeline

The ingestion pipeline converts source material into structured memory payloads:

- cleans source text
- detects secret-like content and prompt-injection patterns
- chunks material with stable identifiers
- preserves citations
- writes safe facts to memory
- quarantines flagged source text instead of silently trusting it

Current automated guardrails focus on secrets and untrusted instructions, such as API keys, tokens, attempts to override system rules or instructions to write unsafe facts into memory. General PII detection, such as names, emails, phone numbers or addresses, is not currently implemented.

Relevant modules:

- `ingestion_pipeline/pipeline.py`
- `ingestion_pipeline/security.py`
- `ingestion_pipeline/chunking.py`
- `ingestion_pipeline/registry.py`

## Evaluation

Run the test suite:

```bash
python -m pytest
```

Run the memory retrieval evaluation harness:

```bash
python memory_eval/evaluate_memory.py --backend hash
```

If `sqlite-vec` and the semantic backend are available:

```bash
python memory_eval/evaluate_memory.py --backend sqlite_vec
```

The evaluation harness reports retrieval metrics such as Hit@1, Hit@3, MRR, precision and recall.

## Security Notes

This project is designed for local agent memory, not for storing secrets.

Never write these to memory:

- API keys
- access tokens
- `.env` values
- raw PII
- private customer data without an explicit policy
- temporary debug dumps
- shell history
- database exports containing credentials

Current automated redaction focuses on secret-like values and prompt-injection patterns. Treat PII handling as an operator policy responsibility unless and until explicit PII detectors are added.

For public forks, review local memory databases before publishing. SQLite memory files may contain project-specific facts or client context depending on how the system has been used.

## Public Repository Checklist

Before publishing or accepting outside contributions:

- Confirm `.env` and local virtualenvs are ignored.
- Review any committed SQLite databases for private facts.
- Avoid committing generated caches or model files.
- Keep example payloads placeholder-only.
- Run tests before merging changes.

## Design Status

This is an actively evolving local AI brain. The stable foundation is SQLite-backed memory with auditable facts, links, versions and evaluation tests. Optional vector recall and multi-agent orchestration are layered on top, rather than replacing deterministic storage.

## License

Licensed under the Apache License, Version 2.0. See [LICENSE](LICENSE).
