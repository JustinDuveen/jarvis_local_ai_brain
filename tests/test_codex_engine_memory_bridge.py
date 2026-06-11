import importlib.util
import importlib.util
import json
import sqlite3
import subprocess
import tempfile
import unittest
import sys
import types
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
CODEX_ENGINE_PATH = PROJECT_ROOT / "codex_engine" / "codex_engine.py"


def _load_codex_module():
    if "openai" not in sys.modules:
        openai_stub = types.ModuleType("openai")

        class AsyncOpenAI:  # pragma: no cover - simple import stub
            def __init__(self, *args, **kwargs):
                pass

        openai_stub.AsyncOpenAI = AsyncOpenAI
        sys.modules["openai"] = openai_stub

    if "dotenv" not in sys.modules:
        dotenv_stub = types.ModuleType("dotenv")

        def load_dotenv(*args, **kwargs):  # pragma: no cover - simple import stub
            return False

        dotenv_stub.load_dotenv = load_dotenv
        sys.modules["dotenv"] = dotenv_stub

    spec = importlib.util.spec_from_file_location("codex_engine_test_module", CODEX_ENGINE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


codex_module = _load_codex_module()
CodexEngine = codex_module.CodexEngine
AgentMemory = codex_module.AgentMemory


class FakeConfig:
    def __init__(self, db_path: Path, scope: str = "replyready"):
        self.memory_db_path = Path(db_path)
        self.memory_scope = scope
        self.memory_import_limit = 2
        self.memory_candidate_limit = 20
        self.memory_summary_limit = 1200
        self.memory_read_timeout_seconds = 2
        self.revision_retention_records = 2
        self.revision_context_char_limit = 800
        self.revision_summary_limit = 800
        self.timeout_ms = 1000
        self.max_revisions = 1
        self.log_metrics = True
        self.models = {
            "orchestrator": "fake-orchestrator",
            "planner": "fake-planner",
            "specialist": "fake-specialist",
            "validator": "fake-validator",
            "judge": "fake-judge",
        }


class FakeLLM:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    async def call(self, model, system, user, json_mode=False, role="other"):
        self.calls.append(
            {
                "model": model,
                "system": system,
                "user": user,
                "json_mode": json_mode,
                "role": role,
            }
        )

        if role in self.responses:
            response = self.responses[role]
        elif role == "planner":
            response = {
                "goal": "Use imported SQLite memory in planning",
                "constraints": [],
                "hidden_assumptions": [],
                "risks": [],
                "required_specialists": ["pricing", "booking"],
                "success_metrics": [
                    {
                        "metric": "planner_prompt_contains_memory",
                        "target": "Imported SQLite memory is visible in the prompt",
                        "how_to_measure": "Prompt capture includes the imported fact keys",
                    }
                ],
                "failure_conditions": [],
                "execution_path": "Use the imported facts and keep the plan bounded.",
            }
        else:
            response = {} if json_mode else ""

        return response, 0, 0


def _make_engine(db_path: Path, scope: str = "replyready", llm=None):
    engine = CodexEngine.__new__(CodexEngine)
    engine.config = FakeConfig(db_path, scope=scope)
    engine.memory = AgentMemory()
    engine.llm = llm or FakeLLM()
    engine.telemetry = {
        "memory_imported_count": 0,
        "memory_imported_classes": [],
        "revision_context_chars": 0,
    }
    engine.plan_cache = None
    return engine


def _build_memory_db(db_path: Path, facts):
    conn = sqlite3.connect(db_path)
    conn.executescript(
        """
        CREATE TABLE memory_events (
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
        CREATE TABLE memory_facts (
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
        """
    )

    for index, fact in enumerate(facts, start=1):
        event_id = f"event-{index}"
        fact_id = f"fact-{index}"
        now = "2026-01-01T00:00:00Z"
        conn.execute(
            """
            INSERT INTO memory_events (
              id, created_at, updated_at, source, event_type, content, metadata,
              importance, confidence, ttl_days, archived
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                event_id,
                now,
                now,
                fact.get("source", "test"),
                fact.get("event_type", "technical_note"),
                fact.get("event_content", fact["key"]),
                json.dumps(fact.get("event_metadata", {}), ensure_ascii=False),
                fact.get("importance", 80),
                fact.get("confidence", 80),
                fact.get("ttl_days", 365),
                0,
            ),
        )
        conn.execute(
            """
            INSERT INTO memory_facts (
              id, event_id, key, value, class, created_at, updated_at,
              confidence, importance, metadata, ttl_days, archived
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                fact_id,
                event_id,
                fact["key"],
                json.dumps(fact["value"], ensure_ascii=False),
                fact["class"],
                now,
                now,
                fact.get("confidence", 80),
                fact.get("importance", 80),
                json.dumps(fact.get("metadata", {}), ensure_ascii=False),
                fact.get("ttl_days", 365),
                0,
            ),
        )

    conn.commit()
    conn.close()


class CodexMemoryBridgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_load_persistent_memory_imports_relevant_facts(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "replyready-memory.db"
            _build_memory_db(
                db_path,
                [
                    {
                        "key": "booking_path",
                        "class": "technical_decision",
                        "value": {"recommendation": "Use Cal.com booking links"},
                        "metadata": {"scope": "global", "helpful_for": ["planner", "orchestrator"]},
                        "confidence": 95,
                        "importance": 90,
                    },
                    {
                        "key": "pricing",
                        "class": "business_fact",
                        "value": {"recommendation": "Use bundled package pricing"},
                        "metadata": {"scope": "replyready", "helpful_for": ["pricing"]},
                        "confidence": 92,
                        "importance": 88,
                    },
                    {
                        "key": "other_project_rule",
                        "class": "workflow_rule",
                        "value": {"recommendation": "Ignore this other project"},
                        "metadata": {"scope": "other-project", "helpful_for": ["other"]},
                        "confidence": 99,
                        "importance": 99,
                    },
                ],
            )

            engine = _make_engine(db_path)
            imported = await engine._load_persistent_memory("pricing workflow for booking", "ReplyReady pricing and Cal.com booking flow")

            self.assertEqual(len(imported), 2)
            self.assertEqual(engine.telemetry["memory_imported_count"], 2)
            self.assertIn("business_fact", engine.telemetry["memory_imported_classes"])
            self.assertIn("technical_decision", engine.telemetry["memory_imported_classes"])
            self.assertEqual(len(engine.memory.imported_facts), 2)
            self.assertEqual(engine.memory.imported_facts[0]["source"], "sqlite_memory")
            self.assertTrue(engine.memory.imported_facts[0]["imported_from_sqlite"])
            self.assertTrue(engine.memory.truth_state["imported_from_sqlite:business_fact::pricing"])

            planner_summary = engine._build_memory_summary(role="planner")
            specialist_summary = engine._build_memory_summary(role="pricing")

            self.assertIn("booking_path", planner_summary)
            self.assertIn("pricing", planner_summary)
            self.assertIn("pricing", specialist_summary)
            self.assertNotIn("booking_path", specialist_summary)

            conflicts = engine.memory.check_consistency("pricing", "Use premium tier")
            self.assertTrue(conflicts)
            self.assertTrue(any("sqlite_memory" in conflict for conflict in conflicts))

    async def test_planner_prompt_includes_bounded_imported_memory(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "replyready-memory.db"
            _build_memory_db(
                db_path,
                [
                    {
                        "key": "booking_path",
                        "class": "technical_decision",
                        "value": {"recommendation": "Use Cal.com booking links"},
                        "metadata": {"scope": "global", "helpful_for": ["planner", "booking"]},
                        "confidence": 97,
                        "importance": 96,
                    },
                    {
                        "key": "pricing_policy",
                        "class": "business_fact",
                        "value": {"recommendation": "Use bundled package pricing"},
                        "metadata": {"scope": "replyready", "helpful_for": ["pricing"]},
                        "confidence": 94,
                        "importance": 92,
                    },
                    {
                        "key": "retention_note",
                        "class": "workflow_rule",
                        "value": {"recommendation": "Keep follow-up within 24 hours"},
                        "metadata": {"scope": "replyready", "helpful_for": ["ops"]},
                        "confidence": 70,
                        "importance": 60,
                    },
                    {
                        "key": "other_project_rule",
                        "class": "workflow_rule",
                        "value": {"recommendation": "Ignore this other project"},
                        "metadata": {"scope": "other-project", "helpful_for": ["other"]},
                        "confidence": 99,
                        "importance": 99,
                    },
                ],
            )

            fake_llm = FakeLLM()
            engine = _make_engine(db_path, llm=fake_llm)
            imported = await engine._load_persistent_memory(
                "pricing workflow for booking",
                "ReplyReady pricing and Cal.com booking flow",
            )
            plan = await engine._plan("Create a booking and pricing workflow", "ReplyReady sales concierge")

            self.assertEqual(len(imported), 2)
            self.assertEqual(engine.telemetry["memory_imported_count"], 2)
            self.assertEqual(engine.memory.imported_facts[0]["source"], "sqlite_memory")
            self.assertEqual(engine.memory.imported_facts[1]["source"], "sqlite_memory")
            self.assertTrue(engine.memory.truth_state["imported_from_sqlite:technical_decision::booking_path"])
            self.assertTrue(engine.memory.truth_state["imported_from_sqlite:business_fact::pricing_policy"])

            planner_prompt = fake_llm.calls[-1]["user"]
            self.assertIn("PREVIOUS DECISIONS:", planner_prompt)
            self.assertIn("booking_path", planner_prompt)
            self.assertIn("pricing_policy", planner_prompt)
            self.assertNotIn("other_project_rule", planner_prompt)
            self.assertEqual(plan["goal"], "Use imported SQLite memory in planning")
            self.assertLessEqual(len(engine.memory.imported_facts), engine.config.memory_import_limit)

    async def test_missing_memory_db_is_noop(self):
        engine = _make_engine(Path(tempfile.gettempdir()) / "does-not-exist.db")
        imported = await engine._load_persistent_memory("any task", "any context")

        self.assertEqual(imported, [])
        self.assertEqual(engine.telemetry["memory_imported_count"], 0)
        self.assertEqual(engine.memory.imported_facts, [])

    async def test_empty_memory_db_is_noop(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "empty-memory.db"
            sqlite3.connect(db_path).close()

            engine = _make_engine(db_path)
            engine.config.memory_read_timeout_seconds = 2
            imported = await engine._load_persistent_memory("any task", "any context")

            self.assertEqual(imported, [])
            self.assertEqual(engine.telemetry["memory_imported_count"], 0)
            self.assertEqual(engine.telemetry["memory_imported_classes"], [])
            self.assertEqual(engine.memory.imported_facts, [])

    async def test_memory_read_timeout_degrades_to_no_imports(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "replyready-memory.db"
            sqlite3.connect(db_path).close()

            engine = _make_engine(db_path)
            engine.config.memory_read_timeout_seconds = 0.01
            original_run = codex_module.subprocess.run

            def timeout_run(*args, **kwargs):
                raise subprocess.TimeoutExpired(cmd=kwargs.get("args", "memory_tool"), timeout=kwargs.get("timeout"))

            codex_module.subprocess.run = timeout_run
            try:
                imported = await engine._load_persistent_memory("any task", "any context")
            finally:
                codex_module.subprocess.run = original_run

            self.assertEqual(imported, [])
            self.assertEqual(engine.telemetry["memory_imported_count"], 0)
            self.assertEqual(engine.telemetry["memory_imported_classes"], [])
            self.assertEqual(engine.memory.imported_facts, [])

    def test_read_memory_tool_passes_configured_timeout(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "replyready-memory.db"
            sqlite3.connect(db_path).close()

            engine = _make_engine(db_path)
            engine.config.memory_read_timeout_seconds = 3.5
            captured = {}
            original_run = codex_module.subprocess.run

            def fake_run(*args, **kwargs):
                captured["timeout"] = kwargs.get("timeout")
                return subprocess.CompletedProcess(
                    args=args[0],
                    returncode=0,
                    stdout=json.dumps({"status": "success", "facts": [], "count": 0}),
                    stderr="",
                )

            codex_module.subprocess.run = fake_run
            try:
                result = engine._read_memory_tool({"limit": 1})
            finally:
                codex_module.subprocess.run = original_run

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["facts"], [])
            self.assertEqual(captured["timeout"], 3.5)

    async def test_successful_run_writes_back_final_decision(self):
        with tempfile.TemporaryDirectory() as tmpdir:
            db_path = Path(tmpdir) / "replyready-memory.db"
            engine = _make_engine(db_path, llm=FakeLLM())

            specialists = {
                "strategy": {
                    "addresses_metric": "db_strategy",
                    "recommendation": "Use Postgres",
                    "confidence": "high",
                    "metrics_impact": "positive",
                }
            }
            validation = {"is_valid": True, "issues": [], "metric_results": [], "failure_results": []}
            judge_report = {
                "scores": {
                    "Metric_Coverage": 9,
                    "Correctness": 9,
                    "Risk_Control": 8,
                    "Usefulness": 9,
                    "Simplicity": 8,
                    "Clarity": 8,
                },
                "ready_to_deliver": True,
                "rationale": "The decision is clear and bounded.",
                "weakest_criterion": "Clarity",
                "final_weighted_score": 8.6,
            }

            result = engine._persist_session_memory(
                task="Pick a persistence layer",
                context="Need a durable storage choice",
                specialists=specialists,
                validation=validation,
                judge_report=judge_report,
            )

            self.assertEqual(result["status"], "success")
            self.assertEqual(engine.telemetry["memory_writeback_count"], 1)
            self.assertIn("workflow_rule", engine.telemetry["memory_writeback_classes"])

            conn = sqlite3.connect(db_path)
            conn.row_factory = sqlite3.Row
            try:
                rows = conn.execute(
                    "SELECT key, class, confidence, importance, value, metadata FROM memory_facts"
                ).fetchall()
            finally:
                conn.close()

            self.assertEqual(len(rows), 1)
            row = rows[0]
            self.assertEqual(row["key"], "db_strategy")
            self.assertEqual(row["class"], "workflow_rule")
            self.assertGreaterEqual(row["confidence"], 90)
            metadata = json.loads(row["metadata"])
            self.assertEqual(metadata["source_system"], "codex_engine")
            self.assertEqual(metadata["entity_id"], "codex_engine")
            value = json.loads(row["value"])
            self.assertEqual(value["metric"], "db_strategy")
            self.assertEqual(value["recommendation"], "Use Postgres")
            self.assertEqual(value["source_role"], "strategy")
            self.assertTrue(value["ready_to_deliver"])

    async def test_semantic_conflict_resolution_catches_related_recommendations_across_metrics(self):
        engine = _make_engine(Path(tempfile.gettempdir()) / "unused.db", llm=FakeLLM(responses={"orchestrator": {"resolution": "choose_first"}}))

        self.assertTrue(
            engine._semantic_conflict_candidate(
                {"recommendation": "Use Postgres"},
                {"recommendation": "Use SQLite"},
            )
        )
        self.assertFalse(
            engine._semantic_conflict_candidate(
                {"recommendation": "Use Cal.com booking links"},
                {"recommendation": "Use bundled package pricing"},
            )
        )

        specialists = {
            "database": {
                "addresses_metric": "database_stack",
                "recommendation": "Use Postgres",
                "confidence": "high",
                "metrics_impact": "positive",
            },
            "storage": {
                "addresses_metric": "storage_choice",
                "recommendation": "Use SQLite",
                "confidence": "high",
                "metrics_impact": "positive",
            },
        }
        resolved = await engine._resolve_conflicts({"goal": "Choose a database", "success_metrics": []}, specialists)

        self.assertEqual(engine.telemetry["conflicts_resolved"], 1)
        self.assertEqual(resolved["database"]["recommendation"], "Use Postgres")
        self.assertEqual(resolved["storage"]["recommendation"], "Use Postgres")
        self.assertTrue(resolved["database"]["conflict_resolution"])
        self.assertTrue(resolved["storage"]["overridden"])


class RevisionCompressionTests(unittest.TestCase):
    def test_revision_state_is_bounded_and_compressed(self):
        engine = _make_engine(Path(tempfile.gettempdir()) / "unused.db")
        revision_state = {
            "base_context": "Improve the ReplyReady engine without expanding prompt size unnecessarily.",
            "summary": "",
            "records": [],
            "token_estimate": engine._estimate_tokens("Improve the ReplyReady engine without expanding prompt size unnecessarily."),
        }

        for loop in range(1, 5):
            revision_state["records"].append(
                engine._build_revision_record(
                    loop=loop,
                    source="judge" if loop % 2 else "validation",
                    weakest=f"criterion-{loop}",
                    rationale=f"Loop {loop} rationale needs better focus on the weakest criterion.",
                    issues=[f"Issue {loop}"],
                    blockers=[
                        {
                            "condition": f"Blocker {loop}",
                            "severity": "high" if loop == 1 else "medium",
                            "evidence": [f"Evidence {loop}"],
                        }
                    ],
                    next_action=f"Fix loop {loop}",
                    score=6.0 + loop * 0.1,
                    return_to="specialist",
                )
            )
            engine._compress_revision_state(revision_state)

        self.assertLessEqual(len(revision_state["records"]), 2)
        self.assertTrue(revision_state["summary"])
        self.assertIn("Loop 1", revision_state["summary"])
        self.assertIn("Blocker 1", revision_state["summary"])
        self.assertIn("weakest=criterion-1", revision_state["summary"])
        self.assertEqual(revision_state["records"][-1]["weakest"], "criterion-4")
        self.assertLessEqual(revision_state["char_estimate"], engine.config.revision_context_char_limit)

        context = engine._build_revision_context(revision_state)
        self.assertIn("COMPRESSED REVISION MEMORY", context)
        self.assertIn("RECENT REVISION LOOPS", context)
        self.assertIn("Fix loop 4", context)
        self.assertNotIn("PREVIOUS CONTEXT", context)


if __name__ == "__main__":
    unittest.main()
