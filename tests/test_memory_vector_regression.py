import importlib.util
import json
import sqlite3
import sys
import tempfile
import types
import unittest
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MEMORY_TOOL_PATH = PROJECT_ROOT / "skills" / "sqlite_proj_memory_skill" / "memory_tool.py"
CODEX_ENGINE_PATH = PROJECT_ROOT / "codex_engine" / "codex_engine.py"


def _load_memory_tool():
    spec = importlib.util.spec_from_file_location("memory_tool_vector_test_module", MEMORY_TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


def _load_codex_engine():
    if "openai" not in sys.modules:
        openai_stub = types.ModuleType("openai")

        class AsyncOpenAI:  # pragma: no cover - import stub
            def __init__(self, *args, **kwargs):
                pass

        openai_stub.AsyncOpenAI = AsyncOpenAI
        sys.modules["openai"] = openai_stub

    if "dotenv" not in sys.modules:
        dotenv_stub = types.ModuleType("dotenv")

        def load_dotenv(*args, **kwargs):  # pragma: no cover - import stub
            return False

        dotenv_stub.load_dotenv = load_dotenv
        sys.modules["dotenv"] = dotenv_stub

    spec = importlib.util.spec_from_file_location("codex_engine_vector_test_module", CODEX_ENGINE_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


memory_tool = _load_memory_tool()
MemoryBrain = memory_tool.MemoryBrain
codex_engine = _load_codex_engine()
CodexEngine = codex_engine.CodexEngine


def _make_fact(*, fact_id, key, fact_class, value, confidence, importance, metadata):
    return {
        "id": fact_id,
        "key": key,
        "class": fact_class,
        "value": value,
        "confidence": confidence,
        "importance": importance,
        "metadata": metadata,
    }


class MemoryVectorRegressionTests(unittest.TestCase):
    def test_vector_writeback_persists_embedding_row(self):
        with tempfile.TemporaryDirectory() as tmpdir_name:
            db_path = Path(tmpdir_name) / "replyready-memory.db"
            brain = MemoryBrain(str(db_path))
            try:
                result = brain.write(
                    {
                        "event": {
                            "content": "Vector writeback regression seed",
                            "source": "unit-test",
                            "event_type": "technical_note",
                        },
                        "facts": [
                            _make_fact(
                                fact_id="fact-vector-writeback",
                                key="vector_writeback",
                                fact_class="technical_decision",
                                value="Store local vector embeddings alongside canonical facts",
                                confidence=92,
                                importance=90,
                                metadata={
                                    "scope": "global",
                                    "helpful_for": ["memory", "retrieval"],
                                    "tags": ["vector", "sqlite"],
                                },
                            )
                        ],
                        "links": [],
                    }
                )

                self.assertEqual(result["status"], "success")
                self.assertEqual(result["vector_results"][0]["action"], "upserted")

                conn = sqlite3.connect(db_path)
                conn.row_factory = sqlite3.Row
                try:
                    row = conn.execute(
                        """
                        SELECT fact_id, model, dimensions, archived, length(embedding) AS blob_len
                        FROM memory_vectors
                        WHERE fact_id = ?
                        LIMIT 1
                        """,
                        ("fact-vector-writeback",),
                    ).fetchone()
                finally:
                    conn.close()

                self.assertIsNotNone(row)
                self.assertEqual(row["fact_id"], "fact-vector-writeback")
                self.assertEqual(row["model"], memory_tool.VECTOR_MODEL)
                self.assertEqual(int(row["dimensions"]), memory_tool.VECTOR_DIMENSIONS)
                self.assertEqual(int(row["archived"]), 0)
                self.assertGreater(int(row["blob_len"]), 0)
            finally:
                brain.close()

    def test_vector_read_merge_returns_fts_and_vector_hits(self):
        with tempfile.TemporaryDirectory() as tmpdir_name:
            db_path = Path(tmpdir_name) / "replyready-memory.db"
            brain = MemoryBrain(str(db_path))
            try:
                brain.write(
                    {
                        "event": {
                            "content": "Vector merge regression seed",
                            "source": "unit-test",
                            "event_type": "technical_note",
                        },
                        "facts": [
                            _make_fact(
                                fact_id="fact-booking",
                                key="booking_path",
                                fact_class="technical_decision",
                                value="Use Cal.com booking links for appointments",
                                confidence=95,
                                importance=95,
                                metadata={
                                    "scope": "global",
                                    "helpful_for": ["booking"],
                                    "tags": ["calcom", "booking"],
                                },
                            ),
                            _make_fact(
                                fact_id="fact-pricing",
                                key="pricing_package",
                                fact_class="business_fact",
                                value="Use bundled package pricing for clinics",
                                confidence=93,
                                importance=90,
                                metadata={
                                    "scope": "global",
                                    "helpful_for": ["pricing"],
                                    "tags": ["pricing", "packages"],
                                },
                            ),
                        ],
                        "links": [],
                    }
                )

                result = brain.read(
                    {
                        "query": "booking",
                        "vector_query": "bundled pricing packages",
                        "classes": ["technical_decision", "business_fact"],
                        "scopes": ["global"],
                        "limit": 5,
                        "vector_limit": 5,
                    }
                )

                self.assertEqual(result["status"], "success")
                self.assertEqual(result["count"], 2)
                keys = {fact["key"] for fact in result["facts"]}
                self.assertSetEqual(keys, {"booking_path", "pricing_package"})
                for fact in result["facts"]:
                    self.assertIn("combined_score", fact)
                    self.assertIn("fts_rank", fact)
                    self.assertIn("vector_rank", fact)
            finally:
                brain.close()

    def test_rerank_orders_exact_key_hits_ahead_of_weaker_candidates(self):
        engine = CodexEngine.__new__(CodexEngine)
        engine.config = types.SimpleNamespace(memory_import_limit=10, memory_scope="replyready")

        facts = [
            {
                "id": "fact-booking",
                "key": "booking_path",
                "value": {"recommendation": "Use Cal.com booking links"},
                "metadata": {"scope": "global", "helpful_for": ["booking"]},
                "confidence": 80,
                "importance": 80,
                "combined_score": 0.02,
                "fts_score": 0.0,
                "vector_score": 0.0,
                "fts_rank": 0,
                "vector_rank": 0,
            },
            {
                "id": "fact-pricing",
                "key": "pricing_package",
                "value": {"recommendation": "Use bundled package pricing"},
                "metadata": {"scope": "global", "helpful_for": ["pricing"]},
                "confidence": 95,
                "importance": 95,
                "combined_score": 0.04,
                "fts_score": 0.0,
                "vector_score": 0.0,
                "fts_rank": 0,
                "vector_rank": 0,
            },
        ]

        ranked = engine._rerank_memory_candidates(facts, "ReplyReady booking path", "Need booking path guidance")

        self.assertEqual(len(ranked), 2)
        self.assertEqual(ranked[0]["key"], "booking_path")
        self.assertGreater(ranked[0]["local_rerank_score"], ranked[1]["local_rerank_score"])


if __name__ == "__main__":
    unittest.main()
