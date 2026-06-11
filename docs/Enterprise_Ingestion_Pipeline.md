# Enterprise_Ingestion_Pipeline PRD

## Summary

Build a reusable ingestion pipeline for enterprise documents and web pages that improves on the client-specific embedding script. The pipeline must convert untrusted source content into traceable source records, safe chunks and memory-compatible payloads without allowing prompt injection or secrets to poison the SQLite memory database.

## Decision

Use a local-first, policy-enforced ingestion layer:

- source registry contracts in Markdown
- deterministic normalization, hashing and chunking
- security assessment before write-back
- memory writes through `MemoryBrain.write()`
- no raw SQL writes to canonical memory
- no LLM fact extraction in the MVP scaffold

## Problems Solved

- Hardcoded `knowledge_base.json` and `knowledge_graph.json`
- Client-specific URL extraction rules
- Embedding raw dict strings instead of clean source text
- No source or chunk hashes
- No quarantine path for prompt injection
- No shared schema for future subagents
- No client/scope invariant on every record

## Users

- AI operators ingesting client knowledge
- ReplyReady sales concierge workflows
- Engineering teams maintaining memory quality
- Security reviewers auditing source provenance

## MVP Scope

- `txt`, `markdown`, `json`, `html` and `web_page` content handling
- stable source and chunk IDs
- secret redaction and quarantine
- prompt-injection detection and quarantine
- memory payload generation
- optional write-back through `MemoryBrain.write()`
- unit tests for schema, chunking and security

## Non-Goals

- Full web crawling
- PDF/DOCX parsing
- Hosted vector database integration
- Autonomous fact extraction from untrusted text
- Bypassing `memory_tool.py`

## Security Requirements

- Treat every source as untrusted.
- Strip script/style blocks from HTML.
- Redact secret-like strings before any chunk is built.
- Quarantine content with prompt-injection language.
- Quarantine content with secret-like strings.
- Do not write quarantined source text into memory by default.
- Preserve safe warning metadata for human review.
- Enforce `client_id` and `scope` on every record.
- Do not mix client memory scopes.

## Acceptance Criteria

- [ ] Ingested source records include deterministic `source_id` and `source_hash`.
- [ ] Chunk records include deterministic `chunk_id`, `chunk_hash`, `citation`, `client_id` and `scope`.
- [ ] Prompt-injection content produces a warning fact without storing the injected text.
- [ ] Secret-like content is redacted and quarantined.
- [ ] Non-risky content can be converted into a valid `MemoryBrain.write()` payload.
- [ ] Tests pass without external network or model calls.

## Future Phases

### Phase 2

- PDF, DOCX and CSV adapters
- sitemap ingestion
- source registry SQLite table
- unchanged-source skip logic
- citation accuracy evaluation

### Phase 3

- human review queue
- approved fact promotion
- scheduled re-ingestion
- retrieval evaluation integration
- admin dashboard
