  Recommended Model

  Use one SQLite memory DB per client plus a project-local ingestion registry.

  client-project/
    AGENTS.md
    memory_sqlite_db/
      client-memory.db
    skills/
      sqlite_proj_memory_skill/
        memory_tool.py
    ingestion_pipeline/
    memory_eval/
    .env
    .model_cache/

  This avoids cross-client leakage and makes it easy to reset, move, back up, or audit one client’s brain.

  1. Install The Brain Into Their Codex Desktop Project

  Copy these folders/files into the client’s Codex project:

  skills/sqlite_proj_memory_skill/
  ingestion_pipeline/
  memory_eval/
  requirements.txt

  Then create their venv:

  python3 -m venv .venv
  source .venv/bin/activate
  python -m pip install --upgrade pip
  python -m pip install -r requirements.txt

  Cache the local embedding model once:

  python -c "from sentence_transformers import SentenceTransformer; SentenceTransformer('all-MiniLM-L6-v2',
  cache_folder='.model_cache/sentence-transformers')"

  2. Configure Their .env

  Use client-specific DB path and scope:

  REPLYREADY_MEMORY_DB_PATH=memory_sqlite_db/client-memory.db
  REPLYREADY_MEMORY_SCOPE=client_acme_clinic

  MEMORY_VECTOR_BACKEND=sqlite_vec
  MEMORY_EMBEDDING_MODEL=all-MiniLM-L6-v2
  MEMORY_EMBEDDING_CACHE_DIR=.model_cache/sentence-transformers

  HF_HUB_OFFLINE=1
  TRANSFORMERS_OFFLINE=1

  Use a stable scope like:

  client_acme_clinic
  client_luxe_dental
  client_skinlab_uk

  Do not reuse replyready for client memory.

  3. Clear Existing Info

  For a new client, do not “clean” an old DB. Create a fresh DB.

  mkdir -p memory_sqlite_db
  mv memory_sqlite_db/client-memory.db memory_sqlite_db/client-memory.old.db 2>/dev/null || true
  .venv/bin/python skills/sqlite_proj_memory_skill/memory_tool.py init

  If init is not currently wired in the CLI, simply running a read/write through MemoryBrain will initialize schema. Better long-
  term: add an explicit init CLI action if missing.

  Avoid deleting old DBs until you have confirmed there is no needed client data.

  4. Add Their Starting Memory

  There are two memory types:

  Durable facts: business-critical, approved truths.

  Examples:

  - clinic name
  - services
  - booking link
  - opening hours
  - locations
  - tone rules
  - compliance rules
  - pricing if approved
  - escalation/handoff rules

  Write these as business_fact, product_fact, pricing_fact, workflow_rule, or constraint.

  Example:

  cat payload.json | .venv/bin/python skills/sqlite_proj_memory_skill/memory_tool.py write -

  Payload shape:

  {
    "event": {
      "content": "Initial approved client memory for Acme Clinic",
      "source": "client_onboarding",
      "event_type": "client_memory_seed",
      "metadata": {
        "scope": "client_acme_clinic",
        "client_id": "acme_clinic"
      },
      "confidence": 95,
      "importance": 90
    },
    "facts": [
      {
        "key": "client.acme_clinic.booking_link",
        "class": "business_fact",
        "value": {
          "summary": "Use the Acme Clinic consultation booking page for qualified booking requests.",
          "url": "https://example.com/book"
        },
        "confidence": 95,
        "importance": 90,
        "metadata": {
          "scope": "client_acme_clinic",
          "client_id": "acme_clinic",
          "source_system": "client_onboarding",
          "helpful_for": ["booking", "handoff", "sales"],
          "tags": ["booking"],
          "decay": "slow"
        }
      }
    ],
    "links": []
  }

  Ingested source chunks: docs/FAQs/pages/brochures. These should enter as research_finding, not final truth, unless reviewed/
  promoted.

  Use:

  from ingestion_pipeline import SourceInput, ingest_source, write_ingestion_to_memory

  The registry will prevent duplicate writes when the same source hash is ingested again.

  5. Rebuild Vectors

  After seeding or ingesting:

  HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MEMORY_EMBEDDING_CACHE_DIR=.model_cache/sentence-transformers \
  .venv/bin/python skills/sqlite_proj_memory_skill/memory_tool.py rebuild_vectors '{"limit":500}'

  6. Validate The Client Brain

  Create a client eval file:

  memory_eval/cases.acme_clinic.json

  Examples:

  - “How do I book?”
  - “What services are offered?”
  - “What should the AI say about pricing?”
  - “Should it diagnose skin conditions?” expected: compliance constraint / handoff rule
  - “What if unsure?” expected: human handoff rule

  Run:

  HF_HUB_OFFLINE=1 TRANSFORMERS_OFFLINE=1 MEMORY_EMBEDDING_CACHE_DIR=.model_cache/sentence-transformers \
  .venv/bin/python memory_eval/evaluate_memory.py --backend sqlite_vec --cases memory_eval/cases.acme_clinic.json --db
  memory_sqlite_db/client-memory.db

  7. Let It Add Memories Over Time

  Only persist memories that pass rules:

  Save:

  - confirmed client decisions
  - corrected answers
  - approved new services/pricing
  - reusable workflow rules
  - validated prompt patterns
  - known failure modes

  Do not save:

  - raw customer private messages
  - temporary chat context
  - uncertain assumptions
  - unapproved medical/pricing claims
  - secrets/API keys

  For agent write-back, keep facts scoped:

  "metadata": {
    "scope": "client_acme_clinic",
    "client_id": "acme_clinic",
    "source_system": "codex_engine",
    "decay": "slow"
  }

  Best Operating Rule

  Use this lifecycle:

  Client source/doc
    -> ingest as research_finding
    -> retrieve/test
    -> human approves important facts
    -> promote to durable fact
    -> rebuild vectors
    -> eval
    -> allow Codex to use as permanent brain

  This gives the client’s Codex Desktop a permanent local brain that grows over time without mixing clients or polluting memory with
  duplicate/raw/untrusted content.