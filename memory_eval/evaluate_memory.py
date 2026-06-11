#!/usr/bin/env python3
"""
ReplyReady memory retrieval evaluation harness.

Examples:
  python memory_eval/evaluate_memory.py --backend hash
  python memory_eval/evaluate_memory.py --backend sqlite_vec --json
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from statistics import mean
from typing import Any


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_CASES_PATH = PROJECT_ROOT / "memory_eval" / "cases.replyready.json"
DEFAULT_DB_PATH = PROJECT_ROOT / "memory_sqlite_db" / "replyready-memory.db"
MEMORY_TOOL_PATH = PROJECT_ROOT / "skills" / "sqlite_proj_memory_skill" / "memory_tool.py"


@dataclass
class CaseResult:
    case_id: str
    mode: str
    query: str
    expected_keys: list[str]
    returned_keys: list[str]
    rank: int | None
    hit_at_1: bool
    hit_at_3: bool
    hit_at_k: bool
    mrr: float
    precision_at_k: float
    recall_at_k: float
    status: str
    error: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "case_id": self.case_id,
            "mode": self.mode,
            "query": self.query,
            "expected_keys": self.expected_keys,
            "returned_keys": self.returned_keys,
            "rank": self.rank,
            "hit_at_1": self.hit_at_1,
            "hit_at_3": self.hit_at_3,
            "hit_at_k": self.hit_at_k,
            "mrr": self.mrr,
            "precision_at_k": self.precision_at_k,
            "recall_at_k": self.recall_at_k,
            "status": self.status,
            "error": self.error,
        }


def _load_memory_tool():
    spec = importlib.util.spec_from_file_location("replyready_memory_eval_tool", MEMORY_TOOL_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"Unable to load memory tool at {MEMORY_TOOL_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _load_cases(path: Path) -> list[dict[str, Any]]:
    cases = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(cases, list):
        raise ValueError("cases file must contain a JSON list")
    return cases


def _case_payload(case: dict[str, Any]) -> dict[str, Any]:
    mode = str(case.get("mode", "hybrid")).strip().lower()
    query = str(case.get("query", "")).strip()
    payload: dict[str, Any] = {
        "limit": int(case.get("limit", 5)),
    }

    for field in ("class", "classes", "scope", "scopes", "helpful_for", "helpful_for_any", "min_confidence", "min_importance"):
        if field in case:
            payload[field] = case[field]

    if mode == "hybrid":
        payload["query"] = query
        payload["query_any"] = case.get("query_any", _query_any(query))
        payload["vector_query"] = query
        payload["vector_limit"] = int(case.get("vector_limit", payload["limit"]))
    elif mode == "semantic":
        payload["vector_query"] = query
        payload["vector_limit"] = int(case.get("vector_limit", payload["limit"]))
    elif mode == "lexical":
        payload["query"] = query
        payload["query_any"] = case.get("query_any", _query_any(query))
    elif mode == "filter":
        pass
    else:
        raise ValueError(f"Unknown case mode: {mode}")

    return payload


def _query_any(query: str) -> list[str]:
    stopwords = {
        "a", "an", "and", "are", "as", "at", "be", "by", "does", "for", "from", "how", "in", "is", "it",
        "of", "on", "or", "the", "to", "we", "what", "where", "which", "with"
    }
    tokens: list[str] = []
    seen = set()
    for token in re.findall(r"[A-Za-z0-9_]+", query.casefold()):
        if len(token) < 3 or token in stopwords or token in seen:
            continue
        seen.add(token)
        tokens.append(token)
        if len(tokens) >= 8:
            break

    chunks = []
    for index in range(0, len(tokens), 2):
        chunk = " ".join(tokens[index:index + 2]).strip()
        if chunk:
            chunks.append(chunk)
    return chunks[:4]


def _score_case(case: dict[str, Any], read_result: dict[str, Any]) -> CaseResult:
    expected_keys = [str(key) for key in case.get("expected_keys", [])]
    returned_keys = [
        str(fact.get("key", ""))
        for fact in read_result.get("facts", [])
        if isinstance(fact, dict) and fact.get("key")
    ]
    expected_set = set(expected_keys)
    returned_set = set(returned_keys)

    rank = None
    for index, key in enumerate(returned_keys, start=1):
        if key in expected_set:
            rank = index
            break

    expected_returned = expected_set & returned_set
    precision = len(expected_returned) / len(returned_keys) if returned_keys else 0.0
    recall = len(expected_returned) / len(expected_set) if expected_set else 0.0

    return CaseResult(
        case_id=str(case.get("id", "")),
        mode=str(case.get("mode", "hybrid")),
        query=str(case.get("query", "")),
        expected_keys=expected_keys,
        returned_keys=returned_keys,
        rank=rank,
        hit_at_1=rank == 1,
        hit_at_3=rank is not None and rank <= 3,
        hit_at_k=rank is not None,
        mrr=(1.0 / rank) if rank else 0.0,
        precision_at_k=precision,
        recall_at_k=recall,
        status="pass" if rank is not None else "fail",
    )


def _error_case(case: dict[str, Any], error: Exception) -> CaseResult:
    return CaseResult(
        case_id=str(case.get("id", "")),
        mode=str(case.get("mode", "hybrid")),
        query=str(case.get("query", "")),
        expected_keys=[str(key) for key in case.get("expected_keys", [])],
        returned_keys=[],
        rank=None,
        hit_at_1=False,
        hit_at_3=False,
        hit_at_k=False,
        mrr=0.0,
        precision_at_k=0.0,
        recall_at_k=0.0,
        status="error",
        error=str(error),
    )


def _aggregate(results: list[CaseResult]) -> dict[str, Any]:
    count = len(results)
    if count == 0:
        return {
            "case_count": 0,
            "hit_at_1": 0.0,
            "hit_at_3": 0.0,
            "hit_at_k": 0.0,
            "mrr": 0.0,
            "precision_at_k": 0.0,
            "recall_at_k": 0.0,
            "errors": 0,
        }

    return {
        "case_count": count,
        "hit_at_1": round(mean(1.0 if result.hit_at_1 else 0.0 for result in results), 4),
        "hit_at_3": round(mean(1.0 if result.hit_at_3 else 0.0 for result in results), 4),
        "hit_at_k": round(mean(1.0 if result.hit_at_k else 0.0 for result in results), 4),
        "mrr": round(mean(result.mrr for result in results), 4),
        "precision_at_k": round(mean(result.precision_at_k for result in results), 4),
        "recall_at_k": round(mean(result.recall_at_k for result in results), 4),
        "errors": sum(1 for result in results if result.status == "error"),
    }


def _print_report(report: dict[str, Any]) -> None:
    summary = report["summary"]
    print("## Memory Evaluation")
    print()
    print(f"- Backend: {report['backend']}")
    print(f"- DB: {report['db_path']}")
    print(f"- Cases: {summary['case_count']}")
    print(f"- Hit@1: {summary['hit_at_1']:.2%}")
    print(f"- Hit@3: {summary['hit_at_3']:.2%}")
    print(f"- Hit@K: {summary['hit_at_k']:.2%}")
    print(f"- MRR: {summary['mrr']:.4f}")
    print(f"- Precision@K: {summary['precision_at_k']:.4f}")
    print(f"- Recall@K: {summary['recall_at_k']:.4f}")
    print(f"- Errors: {summary['errors']}")

    failures = [
        result
        for result in report["results"]
        if not result["hit_at_k"] or result["status"] == "error"
    ]
    if not failures:
        print()
        print("All cases returned at least one expected fact.")
        return

    print()
    print("## Failures")
    for result in failures:
        print()
        print(f"- {result['case_id']} [{result['mode']}]")
        print(f"  expected: {', '.join(result['expected_keys'])}")
        print(f"  returned: {', '.join(result['returned_keys']) or '(none)'}")
        if result.get("error"):
            print(f"  error: {result['error']}")


def run_evaluation(args: argparse.Namespace) -> dict[str, Any]:
    os.environ["REPLYREADY_MEMORY_DB_PATH"] = str(args.db)
    os.environ["MEMORY_VECTOR_BACKEND"] = args.backend
    if args.model:
        os.environ["MEMORY_EMBEDDING_MODEL"] = args.model

    memory_tool = _load_memory_tool()
    cases = _load_cases(args.cases)
    brain = memory_tool.MemoryBrain(str(args.db))
    results: list[CaseResult] = []
    try:
        for case in cases:
            try:
                read_result = brain.read(_case_payload(case))
                results.append(_score_case(case, read_result))
            except Exception as exc:
                results.append(_error_case(case, exc))
    finally:
        brain.close()

    result_dicts = [result.to_dict() for result in results]
    return {
        "backend": args.backend,
        "model": args.model,
        "db_path": str(args.db),
        "cases_path": str(args.cases),
        "summary": _aggregate(results),
        "results": result_dicts,
    }


def parse_args(argv: list[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description="Evaluate ReplyReady memory retrieval quality.")
    parser.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH, help="Path to JSON evaluation cases.")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB_PATH, help="Path to memory SQLite DB.")
    parser.add_argument("--backend", choices=["auto", "hash", "sqlite_vec"], default="auto", help="Vector backend to use.")
    parser.add_argument("--model", default="all-MiniLM-L6-v2", help="Embedding model for sqlite_vec backend.")
    parser.add_argument("--json", action="store_true", help="Print full JSON report.")
    return parser.parse_args(argv)


def main(argv: list[str] | None = None) -> int:
    args = parse_args(argv or sys.argv[1:])
    report = run_evaluation(args)
    if args.json:
        print(json.dumps(report, indent=2, ensure_ascii=False))
    else:
        _print_report(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
