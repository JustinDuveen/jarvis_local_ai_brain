import importlib.util
import json
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MEMORY_TOOL_PATH = PROJECT_ROOT / "skills" / "sqlite_proj_memory_skill" / "memory_tool.py"
HARNESS_PATH = PROJECT_ROOT / "memory_eval" / "evaluate_memory.py"


def _load_module(path: Path, name: str):
    spec = importlib.util.spec_from_file_location(name, path)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


memory_tool = _load_module(MEMORY_TOOL_PATH, "memory_tool_eval_test_module")
eval_harness = _load_module(HARNESS_PATH, "memory_eval_harness_test_module")


class MemoryEvaluationHarnessTests(unittest.TestCase):
    def test_harness_scores_expected_fact_hits(self):
        with tempfile.TemporaryDirectory() as tmpdir_name:
            tmpdir = Path(tmpdir_name)
            db_path = tmpdir / "memory.db"
            cases_path = tmpdir / "cases.json"
            brain = memory_tool.MemoryBrain(str(db_path))
            try:
                brain.write(
                    {
                        "event": {
                            "content": "Evaluation harness seed",
                            "source": "unit-test",
                            "event_type": "test",
                        },
                        "facts": [
                            {
                                "id": "positioning-fact",
                                "key": "replyready.product.positioning",
                                "class": "product_fact",
                                "value": "ReplyReady is a sales concierge for high-intent inbound enquiries.",
                                "confidence": 95,
                                "importance": 95,
                                "metadata": {"scope": "global", "helpful_for": ["positioning"]},
                            },
                            {
                                "id": "pricing-fact",
                                "key": "replyready.pricing.public_page",
                                "class": "pricing_fact",
                                "value": "Starter is 997 per month and Growth is 1997 per month.",
                                "confidence": 95,
                                "importance": 90,
                                "metadata": {"scope": "global", "helpful_for": ["pricing"]},
                            },
                        ],
                    }
                )
            finally:
                brain.close()

            cases_path.write_text(
                json.dumps(
                    [
                        {
                            "id": "positioning",
                            "query": "sales concierge",
                            "expected_keys": ["replyready.product.positioning"],
                            "mode": "lexical",
                            "classes": ["product_fact"],
                            "scopes": ["global"],
                            "limit": 5,
                        },
                        {
                            "id": "pricing",
                            "query": "Starter Growth pricing",
                            "expected_keys": ["replyready.pricing.public_page"],
                            "mode": "lexical",
                            "classes": ["pricing_fact"],
                            "scopes": ["global"],
                            "limit": 5,
                        },
                    ]
                ),
                encoding="utf-8",
            )

            report = eval_harness.run_evaluation(
                Namespace(
                    cases=cases_path,
                    db=db_path,
                    backend="hash",
                    model="all-MiniLM-L6-v2",
                    json=False,
                )
            )

            self.assertEqual(report["summary"]["case_count"], 2)
            self.assertEqual(report["summary"]["hit_at_k"], 1.0)
            self.assertEqual(report["summary"]["errors"], 0)
            self.assertEqual(report["results"][0]["status"], "pass")


if __name__ == "__main__":
    unittest.main()
