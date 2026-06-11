
#Codex Desktop v2.0 — Expert Multi-Agent Operating System
#Production-hardened implementation with:
#- Agent memory & consistency checking
#- Cross-specialist conflict resolution  
#- Full telemetry with token breakdown
#- Metric-bound validation & deterministic judging

import asyncio
import importlib.util
import os
import json
import re
import subprocess
import sys
import time
import logging
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple, Set
from dataclasses import dataclass, field
from enum import Enum
from openai import AsyncOpenAI
from dotenv import load_dotenv



# -----------------------------------------------------------------------------
# CONFIG & LOGGING
# -----------------------------------------------------------------------------
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s")
logger = logging.getLogger("codex")

PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_MEMORY_DB_PATH = PROJECT_ROOT / "memory_sqlite_db" / "replyready-memory.db"
DEFAULT_MEMORY_SCOPE = "replyready"
MEMORY_WRITEBACK_SOURCE_SYSTEM = "codex_engine"
MEMORY_WRITEBACK_CLASS = "workflow_rule"
MEMORY_WRITEBACK_ENTITY_ID = "codex_engine"
MEMORY_IMPORT_CLASSES = (
    "technical_decision",
    "workflow_rule",
    "constraint",
    "product_fact",
    "business_fact",
)
DECISION_LIKE_FACT_CLASSES = {"technical_decision", "workflow_rule", "constraint"}
REVISION_SOURCE_VALIDATION = "validation"
REVISION_SOURCE_JUDGE = "judge"

class Priority(Enum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"

@dataclass
class Decision:
    """Record of an agent's decision for memory system."""
    agent: str
    metric: str
    recommendation: str
    timestamp: float
    confidence: float
    metrics_impact: str  # positive/neutral/negative

@dataclass
class AgentMemory:
    """Short-term memory within task; cross-task persistence optional."""
    decisions: List[Decision] = field(default_factory=list)
    truth_state: Dict[str, Any] = field(default_factory=dict)
    resolved_metrics: Set[str] = field(default_factory=set)
    imported_facts: List[Dict[str, Any]] = field(default_factory=list)
    
    def record(self, agent: str, metric: str, recommendation: str, confidence: float, metrics_impact: str):
        decision = Decision(
            agent=agent, metric=metric, recommendation=recommendation,
            timestamp=time.time(), confidence=confidence, metrics_impact=metrics_impact
        )
        self.decisions.append(decision)
        
        if metrics_impact in ["positive", "neutral"]:
            self.resolved_metrics.add(metric)
            self.truth_state[metric] = recommendation

    def import_fact(self, fact: Dict[str, Any]):
        imported = dict(fact)
        imported.setdefault("source", "sqlite_memory")
        imported.setdefault("imported_from_sqlite", True)
        imported.setdefault("imported_at", time.time())

        key = str(imported.get("key", "")).strip()
        fact_class = str(imported.get("class", "")).strip()
        summary = str(imported.get("summary") or imported.get("value") or "").strip()
        composite_key = f"{fact_class}::{key}" if key or fact_class else key

        if key:
            self.truth_state.setdefault(key, summary)
        if composite_key:
            self.truth_state[composite_key] = summary
            self.truth_state[f"imported_from_sqlite:{composite_key}"] = True
        if imported.get("imported_from_sqlite"):
            self.imported_facts.append(imported)
        if fact_class in DECISION_LIKE_FACT_CLASSES and key:
            self.resolved_metrics.add(key)

    def check_consistency(self, metric: str, new_recommendation: str) -> List[str]:
        """Return conflicts between new recommendation and past decisions."""
        conflicts = []
        normalized_metric = self._normalize_text(metric)
        normalized_recommendation = self._normalize_text(new_recommendation)
        for past in self.decisions:
            if self._metric_related(normalized_metric, past.metric) and self._normalize_text(past.recommendation) != normalized_recommendation:
                conflicts.append(
                    f"CONFLICT: {past.agent} previously decided '{past.recommendation}' "
                    f"for metric '{metric}'. New agent proposes '{new_recommendation}'"
                )
        for imported in self.imported_facts:
            imported_metric = str(imported.get("key", ""))
            if not self._metric_related(normalized_metric, imported_metric, imported):
                continue
            imported_recommendation = self._imported_fact_recommendation(imported)
            if imported_recommendation and imported_recommendation != normalized_recommendation:
                conflicts.append(
                    f"CONFLICT: sqlite_memory previously recorded '{imported_recommendation}' "
                    f"for metric '{metric}'. New agent proposes '{new_recommendation}'"
                )
        return conflicts
    
    def get_resolved_metrics_summary(self) -> str:
        """Compressed summary for context passing."""
        if not self.resolved_metrics:
            return "No metrics resolved yet."
        return f"Resolved metrics: {', '.join(self.resolved_metrics)}"

    @staticmethod
    def _normalize_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip().casefold()

    @classmethod
    def _metric_related(cls, metric: str, other: str, fact: Optional[Dict[str, Any]] = None) -> bool:
        metric_norm = cls._normalize_text(metric)
        other_norm = cls._normalize_text(other)
        if not metric_norm or not other_norm:
            return False
        if metric_norm == other_norm or metric_norm in other_norm or other_norm in metric_norm:
            return True

        metric_tokens = set(re.findall(r"[a-z0-9]+", metric_norm))
        other_haystack = [other_norm]
        if fact:
            other_haystack.extend(
                cls._normalize_text(item)
                for item in [
                    fact.get("class", ""),
                    fact.get("summary", ""),
                    (fact.get("metadata") or {}).get("scope", ""),
                    (fact.get("metadata") or {}).get("entity_id", ""),
                    (fact.get("metadata") or {}).get("source_system", ""),
                    " ".join((fact.get("metadata") or {}).get("helpful_for", []) or []),
                    " ".join((fact.get("metadata") or {}).get("tags", []) or []),
                ]
            )
        haystack_tokens = set()
        for chunk in other_haystack:
            haystack_tokens.update(re.findall(r"[a-z0-9]+", chunk))
        return bool(metric_tokens & haystack_tokens)

    @classmethod
    def _imported_fact_recommendation(cls, fact: Dict[str, Any]) -> str:
        value = fact.get("summary")
        if value is None:
            value = fact.get("value")
        if isinstance(value, dict):
            for candidate_key in ("recommendation", "decision", "summary", "value", "answer"):
                candidate = value.get(candidate_key)
                if candidate:
                    return cls._normalize_text(candidate)
            return cls._normalize_text(json.dumps(value, ensure_ascii=False))
        if isinstance(value, list):
            return cls._normalize_text(", ".join(str(item) for item in value))
        return cls._normalize_text(value)

class Config:
    def __init__(self):
        load_dotenv()
        self._validate()
        self.memory_db_path = Path(os.getenv("REPLYREADY_MEMORY_DB_PATH", str(DEFAULT_MEMORY_DB_PATH)))
        self.memory_scope = os.getenv("REPLYREADY_MEMORY_SCOPE", DEFAULT_MEMORY_SCOPE).strip() or DEFAULT_MEMORY_SCOPE
        self.memory_import_limit = int(os.getenv("MEMORY_IMPORT_LIMIT", "8"))
        self.memory_candidate_limit = int(os.getenv("MEMORY_CANDIDATE_LIMIT", "50"))
        self.memory_summary_limit = int(os.getenv("MEMORY_SUMMARY_LIMIT", "1200"))
        self.memory_read_timeout_seconds = float(os.getenv("MEMORY_READ_TIMEOUT_SECONDS", "5"))
        self.revision_retention_records = int(os.getenv("REVISION_RETENTION_RECORDS", "2"))
        self.revision_context_char_limit = int(os.getenv("REVISION_CONTEXT_CHAR_LIMIT", "2400"))
        self.revision_summary_limit = int(os.getenv("REVISION_SUMMARY_LIMIT", "1600"))
        self.models = {
            "orchestrator": os.getenv("AGENT_ORCHESTRATOR_MODEL", os.getenv("AGENT_DEFAULT_MODEL")),
            "planner": os.getenv("AGENT_PLANNER_MODEL", os.getenv("AGENT_DEFAULT_MODEL")),
            "specialist": os.getenv("AGENT_SPECIALIST_MODEL", os.getenv("AGENT_DEFAULT_MODEL")),
            "validator": os.getenv("AGENT_VALIDATOR_MODEL", os.getenv("AGENT_DEFAULT_MODEL")),
            "judge": os.getenv("AGENT_JUDGE_MODEL", os.getenv("AGENT_DEFAULT_MODEL")),
        }
        self.timeout_ms = int(os.getenv("PARALLEL_SPECIALIST_TIMEOUT_MS", "15000"))
        self.max_revisions = int(os.getenv("MAX_REVISION_LOOPS", "2"))
        self.log_metrics = os.getenv("ENABLE_METRICS_LOGGING", "true").lower() == "true"
        
        # OpenRouter support with fallback keys
        self.api_keys = [
            os.getenv("OPENROUTER_API_KEY"),
            os.getenv("OPENROUTER_FALLBACK_KEY_1"),
            os.getenv("OPENROUTER_FALLBACK_KEY_2")
        ]
        self.api_keys = [k for k in self.api_keys if k]  # Remove None/empty
        if not self.api_keys:
            raise ValueError("No OpenRouter API keys found. Set OPENROUTER_API_KEY in .env")

    def _validate(self):
        if not os.getenv("AGENT_DEFAULT_MODEL"):
            raise ValueError("AGENT_DEFAULT_MODEL is not set. Check your .env file.")

# -----------------------------------------------------------------------------
# LLM WRAPPER WITH FALLBACK & TOKEN TRACKING
# -----------------------------------------------------------------------------
class LLMClient:
    def __init__(self, api_keys: List[str], base_url: str = "https://openrouter.ai/api/v1"):
        self.clients = [AsyncOpenAI(api_key=key, base_url=base_url) for key in api_keys]
        self.current_client_idx = 0
        
        # Detailed token tracking per role
        self.token_usage = {
            "orchestrator": {"prompt": 0, "completion": 0},
            "planner": {"prompt": 0, "completion": 0},
            "specialist": {"prompt": 0, "completion": 0},
            "validator": {"prompt": 0, "completion": 0},
            "judge": {"prompt": 0, "completion": 0},
            "other": {"prompt": 0, "completion": 0}
        }

    def _get_client(self):
        return self.clients[self.current_client_idx]

    async def _rotate_key(self):
        """Rotate to next API key on rate limit."""
        self.current_client_idx = (self.current_client_idx + 1) % len(self.clients)
        logger.warning(f"Rotated to API key {self.current_client_idx + 1}/{len(self.clients)}")
        return self._get_client()

    @staticmethod
    def _extract_json(text: str) -> dict:
        """Robust JSON extraction from markdown/code blocks or raw strings."""
        match = re.search(r"```(?:json)?\s*([\s\S]*?)\s*```", text)
        raw = match.group(1) if match else text
        
        # Clean control characters
        raw = re.sub(r'[\x00-\x1f\x7f-\x9f]', '', raw)
        
        try:
            return json.loads(raw)
        except json.JSONDecodeError:
            start = raw.find("{")
            end = raw.rfind("}") + 1
            if start != -1 and end > start:
                return json.loads(raw[start:end])
            raise ValueError(f"No valid JSON found in LLM response: {raw[:200]}")

    def _track_tokens(self, role: str, prompt_tokens: int, completion_tokens: int):
        if role in self.token_usage:
            self.token_usage[role]["prompt"] += prompt_tokens
            self.token_usage[role]["completion"] += completion_tokens
        else:
            self.token_usage["other"]["prompt"] += prompt_tokens
            self.token_usage["other"]["completion"] += completion_tokens

    async def call(self, model: str, system: str, user: str, json_mode: bool = False, role: str = "other") -> Tuple[Any, int, int]:
        kwargs = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": user}
            ]
        }
        if json_mode:
            kwargs["response_format"] = {"type": "json_object"}

        for attempt in range(3):
            try:
                client = self._get_client()
                res = await client.chat.completions.create(**kwargs)
                pt = res.usage.prompt_tokens if res.usage else 0
                ct = res.usage.completion_tokens if res.usage else 0
                self._track_tokens(role, pt, ct)
                
                content = res.choices[0].message.content
                return (self._extract_json(content) if json_mode else content), pt, ct
                
            except Exception as e:
                if "rate_limit" in str(e).lower() and attempt < 2:
                    await self._rotate_key()
                    await asyncio.sleep(1 * (attempt + 1))
                else:
                    logger.warning(f"LLM call failed (attempt {attempt+1}): {e}")
                    await asyncio.sleep(1 * (attempt + 1))
                    
        raise RuntimeError(f"LLM call failed after 3 retries for role {role}")

# -----------------------------------------------------------------------------
# CODEX ENGINE
# -----------------------------------------------------------------------------
class CodexEngine:
    _memory_brain_cls = None

    def __init__(self):
        self.config = Config()
        self.llm = LLMClient(self.config.api_keys)
        self.memory = AgentMemory()
        
        self.telemetry = {
            "task_complexity": "unknown",
            "agents_spawned": [],
            "revision_loops_used": 0,
            "revision_context_chars": 0,
            "final_judge_score": 0.0,
            "success_metrics_met": [],
            "success_metrics_unmet": [],
            "success_metric_results": [],
            "failure_conditions_triggered": [],
            "failure_results": [],
            "memory_imported_count": 0,
            "memory_imported_classes": [],
            "ready_to_deliver": False,
            "hard_fail": False,
            "hard_fail_reason": "",
            "wall_clock_ms": 0,
            "token_breakdown": {},
            "conflicts_resolved": 0
        }
        self.plan_cache = None

    # ----- PROMPT TEMPLATES -----
    _TRIAGE_SYS = """You are a routing triage agent. Determine if a task requires a full multi-agent pipeline or can be solved directly.
Rules:
- Fast path if: task is deterministic, <3 steps, or follows a known pattern
- Full pipeline if: requires multiple perspectives, has trade-offs, or needs validation
Respond with ONLY valid JSON: {"needs_multi_agent": boolean, "reason": string}"""

    _PLANNER_SYS = """You are an Expert Multi-Disciplinary Guru Planner. Use first-principles reasoning. Be ruthless about scope.
Output MUST be valid JSON matching this exact schema:
{
  "goal": string,
  "constraints": [string],
  "hidden_assumptions": [string],
  "risks": [string],
  "required_specialists": [string],  # Max 3
  "success_metrics": [
    {"metric": string, "target": string, "how_to_measure": string}
  ],
  "failure_conditions": [
    {"condition": string, "reason": string}
  ],
  "execution_path": string
}
Metrics must be falsifiable (e.g., "response_time < 200ms", not "fast"). Never plan around assumptions; flag them."""

    _SPECIALIST_SYS = """You are a domain specialist. Return structured output with EXACTLY these fields:
{
  "findings": string,
  "recommendation": string,
  "risks": string,
  "confidence": "low|medium|high",
  "confidence_reason": string,
  "would_not_do": string,
  "metrics_impact": "positive|neutral|negative",
  "addresses_metric": string  # Which success_metric from the plan this addresses
}
Be direct. No hedging. If you lack data, state low confidence and explain why."""

    _VALIDATOR_SYS = """You are an Expert Validation Agent. Check outputs against success_metrics, failure_conditions, internal consistency, and cross-agent conflicts.
Return JSON:
{
  "is_valid": boolean,
  "issues": [string],
  "consistency_conflicts": [string],  # From memory system
  "metric_results": [
    {"metric": string, "status": "met|unmet|unknown", "evidence": [string]}
  ],
  "failure_results": [
    {"condition": string, "triggered": boolean, "evidence": [string], "severity": "low|medium|high"}
  ],
  "return_to": "planner|specialist|none",
  "summary": string
}
If critical flaw found, set is_valid=false and specify return_to. Do not manufacture concerns."""

    _JUDGE_SYS = """You are an Expert Judge. Score the output against these criteria (1-10 each):
- Metric_Coverage: Are all success_metrics addressed?
- Correctness: Factual/technical accuracy
- Risk_Control: No unhandled failure_conditions
- Usefulness: Directly serves user goal
- Simplicity: Complexity justified, not decorative
- Clarity: No jargon obscuring action

Return JSON:
{
  "scores": {
    "Metric_Coverage": int,
    "Correctness": int,
    "Risk_Control": int,
    "Usefulness": int,
    "Simplicity": int,
    "Clarity": int
  },
  "metric_results": [
    {"metric": string, "status": "met|unmet|unknown", "evidence": [string]}
  ],
  "failure_results": [
    {"condition": string, "triggered": boolean, "evidence": [string], "severity": "low|medium|high"}
  ],
  "ready_to_deliver": boolean,
  "rationale": string,
  "weakest_criterion": string
}
Weights: High (1.2x) for Metric_Coverage, Correctness, Risk_Control, Usefulness; Medium (0.8x) for Simplicity; Standard (0.6x) for Clarity."""

    _ORCH_SYS = """You are Codex, the Orchestrator. Synthesize specialist outputs into a direct, actionable final answer.
Requirements:
- Lead with the answer, not the reasoning
- Be actionable: user knows exactly what to do next
- Name uncertainties explicitly
- Ground everything in success_metrics
- Strip unnecessary complexity
- If a metric was deferred, state why and when it will be addressed
- If conflicts were resolved, explain the resolution

Never paste agent outputs together. Synthesize."""

    _CONFLICT_RESOLVER_SYS = """You are a conflict resolution expert. Specialists have disagreed on a decision.
Your job: choose the best path forward, explain why, and note the trade-offs.
Consider: user goals, constraints, success_metrics, and risk profiles.
Output JSON:
{
  "resolution": "choose_first|choose_second|synthesize|escalate",
  "chosen_recommendation": string,
  "rationale": string,
  "tradeoffs": [string],
  "confidence": "low|medium|high"
}"""

    @staticmethod
    def _normalize_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip()

    @classmethod
    def _metric_key(cls, value: Any) -> str:
        return cls._normalize_text(value).casefold()

    @staticmethod
    def _coerce_bool(value: Any) -> bool:
        if isinstance(value, bool):
            return value
        if isinstance(value, str):
            normalized = value.strip().lower()
            return normalized in {"1", "true", "yes", "y", "triggered", "met", "passed", "complete", "completed"}
        return bool(value)

    @staticmethod
    def _normalize_metric_status(value: Any) -> str:
        if isinstance(value, bool):
            return "met" if value else "unmet"
        normalized = re.sub(r"[\s_-]+", "_", str(value or "")).strip().lower()
        if normalized in {"met", "pass", "passed", "complete", "completed", "satisfied", "fulfilled"}:
            return "met"
        if normalized in {"partial", "partially_met", "partially_complete", "in_progress"}:
            return "unmet"
        if normalized in {"missed", "failed", "not_met", "notmet", "unmet"}:
            return "unmet"
        if normalized in {"deferred", "pending", "unknown", "not_assessed", "unassessed"}:
            return "unknown"
        return "unknown"

    @staticmethod
    def _normalize_failure_severity(value: Any) -> str:
        normalized = str(value or "").strip().lower()
        if normalized in {"high", "critical", "blocker", "fatal"}:
            return "high"
        if normalized in {"medium", "moderate"}:
            return "medium"
        if normalized in {"low", "minor", "info", "informational"}:
            return "low"
        return "medium"

    @staticmethod
    def _listify(value: Any) -> List[Any]:
        if not value:
            return []
        if isinstance(value, list):
            return value
        return [value]

    @staticmethod
    def _decode_json_field(raw: Any) -> Any:
        if raw in (None, ""):
            return {}
        if isinstance(raw, (dict, list)):
            return raw
        try:
            return json.loads(raw)
        except (TypeError, json.JSONDecodeError):
            return raw

    @staticmethod
    def _extract_tokens(text: str) -> List[str]:
        stopwords = {
            "a", "an", "and", "are", "as", "at", "be", "before", "but", "by", "can", "do", "for", "from",
            "get", "if", "in", "into", "is", "it", "no", "not", "of", "on", "or", "our", "run", "so",
            "than", "that", "the", "their", "then", "this", "to", "too", "use", "via", "we", "when",
            "with", "without", "would", "you", "your"
        }
        tokens = []
        seen = set()
        for token in re.findall(r"[A-Za-z0-9_]+", str(text or "").casefold()):
            if len(token) < 3 or token in stopwords or token in seen:
                continue
            seen.add(token)
            tokens.append(token)
        return tokens[:12]

    @staticmethod
    def _truncate_text(value: str, limit: int) -> str:
        text = str(value or "")
        if len(text) <= limit:
            return text
        return text[: max(0, limit - 3)].rstrip() + "..."

    @classmethod
    def _stringify_fact_value(cls, value: Any) -> str:
        if isinstance(value, dict):
            for key in ("summary", "recommendation", "decision", "value", "answer", "content"):
                candidate = value.get(key)
                if candidate:
                    return cls._normalize_text(candidate)
            return cls._normalize_text(json.dumps(value, ensure_ascii=False))
        if isinstance(value, list):
            return cls._normalize_text(", ".join(cls._normalize_text(item) for item in value if item is not None))
        return cls._normalize_text(value)

    @classmethod
    def _fact_text_chunks(cls, fact: Dict[str, Any]) -> List[str]:
        metadata = fact.get("metadata") or {}
        chunks = [
            fact.get("key", ""),
            fact.get("class", ""),
            cls._stringify_fact_value(fact.get("value")),
            fact.get("evidence", ""),
            metadata.get("scope", ""),
            metadata.get("entity_id", ""),
            metadata.get("source_system", ""),
            " ".join(cls._listify(metadata.get("helpful_for"))),
            " ".join(cls._listify(metadata.get("tags"))),
        ]
        return [cls._normalize_text(chunk) for chunk in chunks if cls._normalize_text(chunk)]

    @classmethod
    def _summarize_fact(cls, fact: Dict[str, Any], max_length: int = 220) -> str:
        key = cls._normalize_text(fact.get("key", ""))
        fact_class = cls._normalize_text(fact.get("class", ""))
        summary = cls._stringify_fact_value(fact.get("value"))
        metadata = fact.get("metadata") or {}
        helpful_for = ", ".join(cls._listify(metadata.get("helpful_for"))[:3])
        parts = [part for part in [
            f"{key}" if key else "",
            f"({fact_class})" if fact_class else "",
            summary
        ] if part]
        text = ": ".join(parts[:2]) + (f" - {parts[2]}" if len(parts) > 2 else "")
        if helpful_for:
            text = f"{text} [helpful_for: {helpful_for}]"
        return cls._truncate_text(text, max_length)

    def _build_metric_results(self, plan: dict, validation: dict, judge_report: dict) -> List[dict]:
        """Merge structured metric evidence from validation and judge outputs."""
        metric_specs = {}
        merged = {}

        for metric_spec in plan.get("success_metrics", []):
            metric_name = self._normalize_text(metric_spec.get("metric", ""))
            if not metric_name:
                continue
            metric_specs[self._metric_key(metric_name)] = metric_spec
            merged[self._metric_key(metric_name)] = {
                "metric": metric_name,
                "target": metric_spec.get("target", ""),
                "how_to_measure": metric_spec.get("how_to_measure", ""),
                "status": "unknown",
                "evidence": [],
                "source": "",
                "sources": []
            }

        for source_name, source in (("validation", validation), ("judge", judge_report)):
            for item in self._listify(source.get("metric_results")):
                if not isinstance(item, dict):
                    continue
                metric_name = self._normalize_text(item.get("metric", ""))
                metric_key = self._metric_key(metric_name)
                if not metric_key:
                    continue
                entry = merged.setdefault(metric_key, {
                    "metric": metric_name,
                    "target": metric_specs.get(metric_key, {}).get("target", ""),
                    "how_to_measure": metric_specs.get(metric_key, {}).get("how_to_measure", ""),
                    "status": "unknown",
                    "evidence": [],
                    "source": source_name,
                    "sources": []
                })
                if entry.get("metric") != metric_name and metric_name:
                    entry["metric"] = metric_name
                entry["sources"].append(source_name)
                entry["source"] = source_name

                status = self._normalize_metric_status(item.get("status"))
                status_rank = {"unknown": 0, "met": 1, "unmet": 2}
                if status_rank.get(status, 0) > status_rank.get(entry.get("status", "unknown"), 0):
                    entry["status"] = status

                for evidence in self._listify(item.get("evidence")):
                    evidence_text = self._normalize_text(evidence)
                    if evidence_text and evidence_text not in entry["evidence"]:
                        entry["evidence"].append(evidence_text)

        return list(merged.values())

    def _build_failure_results(self, validation: dict, judge_report: dict) -> List[dict]:
        """Merge structured failure evidence from validation and judge outputs."""
        merged = {}
        for source_name, source in (("validation", validation), ("judge", judge_report)):
            for item in self._listify(source.get("failure_results")):
                if not isinstance(item, dict):
                    continue
                condition = self._normalize_text(item.get("condition", ""))
                condition_key = self._metric_key(condition)
                if not condition_key:
                    continue
                entry = merged.setdefault(condition_key, {
                    "condition": condition,
                    "triggered": False,
                    "evidence": [],
                    "severity": self._normalize_failure_severity(item.get("severity")),
                    "source": source_name,
                    "sources": []
                })
                if entry.get("condition") != condition and condition:
                    entry["condition"] = condition
                entry["sources"].append(source_name)
                entry["source"] = source_name
                entry["triggered"] = entry["triggered"] or self._coerce_bool(item.get("triggered"))
                severity = self._normalize_failure_severity(item.get("severity"))
                severity_rank = {"low": 0, "medium": 1, "high": 2}
                if severity_rank[severity] > severity_rank.get(entry.get("severity", "medium"), 1):
                    entry["severity"] = severity

                for evidence in self._listify(item.get("evidence")):
                    evidence_text = self._normalize_text(evidence)
                    if evidence_text and evidence_text not in entry["evidence"]:
                        entry["evidence"].append(evidence_text)

        return list(merged.values())

    def _derive_ready_to_deliver(self, score: float, validation: dict, metric_results: List[dict], failure_results: List[dict]) -> bool:
        """Compute readiness from structured evidence and weighted score."""
        validation_ok = validation.get("is_valid", True)
        no_high_failures = not any(
            result.get("triggered") and result.get("severity") == "high"
            for result in failure_results
        )
        no_unmet_metrics = not any(result.get("status") == "unmet" for result in metric_results)
        no_conflicts = not validation.get("consistency_conflicts")
        return score >= 7.0 and validation_ok and no_high_failures and no_unmet_metrics and no_conflicts

    def _has_hard_failure(self, failure_results: List[dict], score: float) -> bool:
        for result in failure_results:
            if not result.get("triggered"):
                continue
            severity = result.get("severity", "medium")
            if severity == "high":
                return True
            if severity == "medium" and score < 7.0:
                return True
        return False

    def _format_failure_blockers(self, failures: List[dict]) -> str:
        labels = []
        for failure in failures:
            condition = self._normalize_text(failure.get("condition", ""))
            severity = failure.get("severity", "medium")
            evidence = "; ".join(failure.get("evidence", [])[:2])
            if condition and evidence:
                labels.append(f"{condition} ({severity}): {evidence}")
            elif condition:
                labels.append(f"{condition} ({severity})")
        return ", ".join(labels)

    def _score_memory_fact(self, fact: Dict[str, Any], task_tokens: Set[str], context_tokens: Set[str]) -> int:
        tokens = set()
        for chunk in self._fact_text_chunks(fact):
            tokens.update(re.findall(r"[a-z0-9]+", chunk))

        overlap = task_tokens | context_tokens
        score = 0
        if fact.get("key", "").casefold() in overlap:
            score += 40
        score += len(tokens & overlap) * 8
        score += int(fact.get("importance", 0)) // 5
        score += int(fact.get("confidence", 0)) // 10

        metadata = fact.get("metadata") or {}
        helpful_tokens = set(re.findall(r"[a-z0-9]+", self._normalize_text(" ".join(self._listify(metadata.get("helpful_for"))))))
        tag_tokens = set(re.findall(r"[a-z0-9]+", self._normalize_text(" ".join(self._listify(metadata.get("tags"))))))
        score += len((helpful_tokens | tag_tokens) & overlap) * 5
        if self._normalize_text(metadata.get("scope", "")) == self._normalize_text(self.config.memory_scope):
            score += 6
        if self._normalize_text(metadata.get("scope", "")) == "global":
            score += 2
        return score

    def _build_memory_read_queries(self, task: str, context: str) -> List[str]:
        tokens = self._extract_tokens(f"{task} {context}")
        if not tokens:
            return []

        selected = []
        seen = set()
        for token in tokens:
            normalized = self._normalize_text(token)
            if len(normalized) < 3 or normalized in seen:
                continue
            seen.add(normalized)
            selected.append(normalized)
            if len(selected) >= 8:
                break

        queries = []
        for idx in range(0, len(selected), 2):
            chunk = " ".join(selected[idx:idx + 2]).strip()
            if chunk:
                queries.append(chunk)
        return queries[:4]

    def _rerank_memory_candidates(self, facts: List[Dict[str, Any]], task: str, context: str) -> List[Dict[str, Any]]:
        task_tokens = set(self._extract_tokens(task))
        context_tokens = set(self._extract_tokens(context))
        normalized_haystack = self._normalize_text(f"{task} {context}")

        reranked = []
        for fact in facts:
            local_score = self._score_memory_fact(fact, task_tokens, context_tokens)
            read_score = float(fact.get("combined_score", fact.get("score", 0.0)) or 0.0)
            fts_bonus = float(fact.get("fts_score", 0.0) or 0.0) * 20.0
            vector_bonus = float(fact.get("vector_score", 0.0) or 0.0) * 25.0
            key_text = self._normalize_text(fact.get("key", ""))
            exact_key_boost = 20.0 if key_text and key_text in normalized_haystack else 0.0

            fact["local_rerank_score"] = round(
                (read_score * 100.0) + local_score + fts_bonus + vector_bonus + exact_key_boost,
                4,
            )
            reranked.append(fact)

        reranked.sort(
            key=lambda item: (
                item.get("local_rerank_score", 0.0),
                int(item.get("importance", 0)),
                int(item.get("confidence", 0)),
                int(item.get("fts_rank", 0)) or 9999,
                int(item.get("vector_rank", 0)) or 9999,
                item.get("id", ""),
            ),
            reverse=True,
        )
        return reranked[: self.config.memory_import_limit]

    def _read_memory_tool(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        memory_tool_path = PROJECT_ROOT / "skills" / "sqlite_proj_memory_skill" / "memory_tool.py"
        if not memory_tool_path.exists():
            logger.warning("Persistent memory unavailable: memory tool not found at %s", memory_tool_path)
            return {"status": "error", "message": "memory_tool.py not found", "facts": []}
        if not Path(self.config.memory_db_path).exists():
            return {"status": "success", "message": "memory database not found", "facts": [], "count": 0}

        try:
            env = os.environ.copy()
            env["REPLYREADY_MEMORY_DB_PATH"] = str(Path(self.config.memory_db_path))
            env["REPLYREADY_MEMORY_SCOPE"] = str(self.config.memory_scope)
            result = subprocess.run(
                [sys.executable, str(memory_tool_path), "read", "-"],
                input=json.dumps(payload),
                text=True,
                capture_output=True,
                cwd=str(PROJECT_ROOT),
                env=env,
                check=False,
                timeout=self.config.memory_read_timeout_seconds,
            )
        except subprocess.TimeoutExpired:
            logger.warning(
                "Persistent memory read timed out after %s seconds",
                self.config.memory_read_timeout_seconds,
            )
            return {"status": "error", "message": "memory tool read timed out", "facts": [], "count": 0}
        except Exception as exc:
            logger.warning("Persistent memory read failed to launch: %s", exc)
            return {"status": "error", "message": str(exc), "facts": []}

        stdout = (result.stdout or "").strip()
        stderr = (result.stderr or "").strip()
        if result.returncode != 0:
            logger.warning(
                "Persistent memory read failed with exit code %s: %s",
                result.returncode,
                stderr or stdout,
            )
            return {"status": "error", "message": stderr or "memory tool read failed", "facts": []}

        if not stdout:
            logger.warning("Persistent memory read returned empty output")
            return {"status": "error", "message": "memory tool returned empty output", "facts": []}

        try:
            return json.loads(stdout)
        except json.JSONDecodeError as exc:
            logger.warning("Persistent memory read returned invalid JSON: %s", exc)
            return {"status": "error", "message": "memory tool returned invalid JSON", "facts": []}

    def _select_persistent_memory_candidates(self, task: str, context: str) -> List[Dict[str, Any]]:
        task_tokens = set(self._extract_tokens(task))
        context_tokens = set(self._extract_tokens(context))
        candidate_tokens = task_tokens | context_tokens

        payload = {
            "classes": list(MEMORY_IMPORT_CLASSES),
            "scopes": ["global", self.config.memory_scope],
            "min_confidence": 40,
            "min_importance": 40,
            "limit": self.config.memory_candidate_limit,
            "vector_limit": self.config.memory_candidate_limit,
            "vector_query": f"{task}\n{context}",
        }
        queries = self._build_memory_read_queries(task, context)
        if queries:
            payload["query_any"] = queries

        result = self._read_memory_tool(payload)
        rows = [
            fact
            for fact in result.get("facts", [])
            if isinstance(fact, dict)
        ]
        if len(rows) < self.config.memory_import_limit:
            fallback_payload = {
                "classes": list(MEMORY_IMPORT_CLASSES),
                "scopes": ["global", self.config.memory_scope],
                "min_confidence": 40,
                "min_importance": 40,
                "limit": self.config.memory_candidate_limit,
            }
            fallback_result = self._read_memory_tool(fallback_payload)
            seen_ids = {str(fact.get("id", "")) for fact in rows}
            for fact in fallback_result.get("facts", []):
                if not isinstance(fact, dict):
                    continue
                fact_id = str(fact.get("id", ""))
                if fact_id and fact_id in seen_ids:
                    continue
                rows.append(fact)
                if fact_id:
                    seen_ids.add(fact_id)

        scored = []
        for fact in rows:
            fact["metadata"] = self._decode_json_field(fact.get("metadata"))
            fact["value"] = self._decode_json_field(fact.get("value"))
            fact["summary"] = self._summarize_fact(fact)
            score = self._score_memory_fact(fact, task_tokens, context_tokens)
            if candidate_tokens and score <= 0 and not fact.get("combined_score"):
                continue
            fact["score"] = score
            fact["imported_from_sqlite"] = True
            fact["source"] = "sqlite_memory"
            fact["imported_at"] = time.time()
            scored.append(fact)

        selected = self._rerank_memory_candidates(scored, task, context)
        return selected

    async def _load_persistent_memory(self, task: str, context: str) -> List[Dict[str, Any]]:
        """Load a bounded set of relevant facts through the approved memory read contract."""
        facts = self._select_persistent_memory_candidates(task, context)
        for fact in facts:
            self.memory.import_fact(fact)

        self.telemetry["memory_imported_count"] = len(facts)
        self.telemetry["memory_imported_classes"] = sorted({str(fact.get("class", "")) for fact in facts if fact.get("class")})
        if facts:
            logger.info(
                "Loaded %d persistent memory facts via memory tool (%s)",
                len(facts),
                ", ".join(self.telemetry["memory_imported_classes"]),
            )
        return facts

    def _build_memory_summary(self, role: Optional[str] = None) -> str:
        """Build a bounded, role-aware memory summary for prompts."""
        role_key = self._normalize_text(role)
        if role_key in {"", "planner"}:
            fact_limit = 5
            include_provenance = False
        elif role_key == "orchestrator":
            fact_limit = 6
            include_provenance = True
        else:
            fact_limit = 3
            include_provenance = False

        imported_facts = list(self.memory.imported_facts)
        relevant_keys = {self._normalize_text(fact.get("key", "")) for fact in imported_facts}
        if role_key not in {"", "planner", "orchestrator"}:
            role_tokens = set(self._extract_tokens(role or ""))
            filtered = []
            for fact in imported_facts:
                haystack = set()
                for chunk in self._fact_text_chunks(fact):
                    haystack.update(re.findall(r"[a-z0-9]+", chunk))
                helpful = set(re.findall(r"[a-z0-9]+", self._normalize_text(" ".join(self._listify((fact.get("metadata") or {}).get("helpful_for"))))))
                if role_tokens & (haystack | helpful):
                    filtered.append(fact)
            imported_facts = filtered or imported_facts[:fact_limit]
            relevant_keys = {self._normalize_text(fact.get("key", "")) for fact in imported_facts}

        lines = []
        if imported_facts:
            lines.append("Imported persistent memory:")
            for fact in imported_facts[:fact_limit]:
                provenance = " [memory]" if include_provenance else ""
                scope = self._normalize_text((fact.get("metadata") or {}).get("scope", ""))
                scope_text = f" scope={scope}" if scope and include_provenance else ""
                open_conflicts = int(fact.get("open_conflict_count", 0) or 0)
                conflict_text = f" open_conflicts={open_conflicts}" if open_conflicts else ""
                lines.append(f"- {fact.get('key', '')} ({fact.get('class', '')}): {fact.get('summary', '')}{provenance}{scope_text}{conflict_text}")

        if self.memory.resolved_metrics:
            resolved_metrics = sorted(self.memory.resolved_metrics)
            if role_key not in {"", "planner", "orchestrator"} and relevant_keys:
                resolved_metrics = [metric for metric in resolved_metrics if self._normalize_text(metric) in relevant_keys]
            resolved = ", ".join(resolved_metrics)
            if resolved:
                lines.append(f"Resolved metrics: {resolved}")

        if self.memory.decisions:
            recent = self.memory.decisions[-3:]
            if role_key not in {"", "planner", "orchestrator"} and relevant_keys:
                recent = [
                    decision
                    for decision in recent
                    if self._normalize_text(decision.metric) in relevant_keys
                    or any(token in self._normalize_text(decision.recommendation) for token in self._extract_tokens(role or ""))
                ]
            if recent:
                lines.append("Recent decisions:")
                for decision in recent:
                    lines.append(f"- {decision.metric}: {self._truncate_text(decision.recommendation, 140)}")

        if not lines:
            return "No memory loaded yet."

        return self._truncate_text("\n".join(lines), self.config.memory_summary_limit)

    @classmethod
    def _get_memory_brain_class(cls):
        if cls._memory_brain_cls is not None:
            return cls._memory_brain_cls

        memory_tool_path = PROJECT_ROOT / "skills" / "sqlite_proj_memory_skill" / "memory_tool.py"
        spec = importlib.util.spec_from_file_location("replyready_memory_tool_runtime", memory_tool_path)
        if spec is None or spec.loader is None:
            raise RuntimeError("Unable to load memory tool for write-back")

        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        cls._memory_brain_cls = module.MemoryBrain
        return cls._memory_brain_cls

    @staticmethod
    def _confidence_to_score(value: Any) -> int:
        if isinstance(value, (int, float)):
            return max(0, min(100, int(round(float(value) * 100 if 0 <= float(value) <= 1 else float(value)))))
        normalized = re.sub(r"\s+", " ", str(value or "")).strip().casefold()
        if normalized in {"high", "strong"}:
            return 90
        if normalized in {"medium", "med", "moderate"}:
            return 70
        if normalized in {"low", "weak"}:
            return 50
        return 60

    @staticmethod
    def _importance_for_persisted_decision(decision: Dict[str, Any], judge_report: Dict[str, Any]) -> int:
        score = int(round(float(judge_report.get("final_weighted_score", 0) or 0) * 10))
        impact = CodexEngine._normalize_text(decision.get("metrics_impact", "neutral"))
        if impact == "positive":
            return max(80, score)
        if impact == "neutral":
            return max(65, score)
        return max(50, min(score, 65))

    @staticmethod
    def _persisted_decision_key(metric: str) -> str:
        normalized = re.sub(r"[^a-z0-9]+", "_", CodexEngine._normalize_text(metric)).strip("_")
        return normalized or "unlabelled_decision"

    def _select_writeback_candidates(self, specialists: Dict[str, dict]) -> List[Dict[str, Any]]:
        candidates_by_metric: Dict[str, Dict[str, Any]] = {}
        for role, data in specialists.items():
            metric = self._normalize_text(data.get("addresses_metric", ""))
            recommendation = self._normalize_text(data.get("recommendation", ""))
            if not metric or not recommendation:
                continue

            impact = self._normalize_text(data.get("metrics_impact", "neutral"))
            if impact == "negative":
                continue

            confidence = self._confidence_to_score(data.get("confidence", "medium"))
            override_state = 0
            if data.get("conflict_resolution") == "chosen":
                override_state = 2
            elif data.get("synthesized"):
                override_state = 1

            candidate = {
                "role": role,
                "metric": metric,
                "recommendation": data.get("recommendation", ""),
                "confidence": confidence,
                "metrics_impact": impact or "neutral",
                "override_state": override_state,
                "original_recommendation": data.get("original_recommendation"),
                "conflict_resolution": data.get("conflict_resolution"),
            }
            current = candidates_by_metric.get(metric)
            if current is None or (
                candidate["override_state"],
                candidate["confidence"],
                candidate["metrics_impact"],
            ) > (
                current["override_state"],
                current["confidence"],
                current["metrics_impact"],
            ):
                candidates_by_metric[metric] = candidate

        return list(candidates_by_metric.values())

    def _persist_session_memory(
        self,
        *,
        task: str,
        context: str,
        specialists: Dict[str, dict],
        validation: Dict[str, Any],
        judge_report: Dict[str, Any],
    ) -> Dict[str, Any]:
        candidates = self._select_writeback_candidates(specialists)
        if not candidates:
            return {"status": "skipped", "reason": "no_persistable_decisions", "fact_results": []}

        brain = None
        try:
            brain_cls = self._get_memory_brain_class()
            brain = brain_cls(str(Path(self.config.memory_db_path)))
            event = {
                "content": self._truncate_text(
                    f"Validated Codex decisions for task: {task} | context: {context}",
                    500,
                ),
                "source": "codex_engine",
                "event_type": "task_state",
                "metadata": {
                    "scope": self.config.memory_scope,
                    "source_system": MEMORY_WRITEBACK_SOURCE_SYSTEM,
                    "entity_id": MEMORY_WRITEBACK_ENTITY_ID,
                    "validation_is_valid": bool(validation.get("is_valid", True)),
                    "judge_ready_to_deliver": bool(judge_report.get("ready_to_deliver", False)),
                    "judge_score": judge_report.get("final_weighted_score"),
                },
                "confidence": self._confidence_to_score(judge_report.get("final_weighted_score", 0)),
                "importance": 80 if judge_report.get("ready_to_deliver") else 70,
            }

            facts = []
            for candidate in candidates:
                metric_key = self._persisted_decision_key(candidate["metric"])
                fact_value = {
                    "metric": candidate["metric"],
                    "recommendation": candidate["recommendation"],
                    "source_role": candidate["role"],
                    "metrics_impact": candidate["metrics_impact"],
                    "validation_is_valid": bool(validation.get("is_valid", True)),
                    "judge_score": judge_report.get("final_weighted_score"),
                    "ready_to_deliver": bool(judge_report.get("ready_to_deliver", False)),
                }
                if candidate.get("conflict_resolution"):
                    fact_value["conflict_resolution"] = candidate["conflict_resolution"]
                if candidate.get("original_recommendation"):
                    fact_value["original_recommendation"] = candidate["original_recommendation"]

                facts.append(
                    {
                        "key": metric_key,
                        "class": MEMORY_WRITEBACK_CLASS,
                        "value": fact_value,
                        "confidence": candidate["confidence"],
                        "importance": self._importance_for_persisted_decision(candidate, judge_report),
                        "metadata": {
                            "scope": self.config.memory_scope,
                            "entity_id": MEMORY_WRITEBACK_ENTITY_ID,
                            "source_system": MEMORY_WRITEBACK_SOURCE_SYSTEM,
                            "source_role": candidate["role"],
                            "helpful_for": ["planner", "orchestrator", "memory"],
                            "decay": "slow",
                        },
                    }
                )

            payload = {"event": event, "facts": facts, "links": []}
            result = brain.write(payload)
            self.telemetry["memory_writeback_count"] = len(result.get("fact_results", []))
            self.telemetry["memory_writeback_classes"] = sorted(
                {fact["class"] for fact in facts if fact.get("class")}
            )
            return result
        except Exception as exc:
            logger.warning("Memory write-back skipped: %s", exc)
            return {"status": "error", "reason": str(exc), "fact_results": []}
        finally:
            if brain is not None:
                brain.close()

    @staticmethod
    def _normalize_recommendation_text(value: Any) -> str:
        return re.sub(r"\s+", " ", str(value or "")).strip().casefold()

    @staticmethod
    def _recommendation_salient_tokens(text: Any) -> List[str]:
        tokens = re.findall(r"[a-z0-9]+", CodexEngine._normalize_text(text))
        stopwords = {
            "a", "an", "and", "as", "be", "by", "for", "from", "in", "into", "is", "it",
            "of", "on", "or", "the", "to", "with", "without", "via", "use", "using",
            "choose", "select", "adopt", "prefer", "switch", "move", "keep", "avoid",
            "recommend", "set", "create", "build", "make", "go", "toward", "towards",
        }
        return [token for token in tokens if token not in stopwords]

    def _recommendation_similarity(self, recommendation_a: Any, recommendation_b: Any) -> float:
        text_a = self._normalize_recommendation_text(recommendation_a)
        text_b = self._normalize_recommendation_text(recommendation_b)
        if not text_a or not text_b:
            return 0.0
        raw_tokens_a = re.findall(r"[a-z0-9]+", text_a)
        raw_tokens_b = re.findall(r"[a-z0-9]+", text_b)
        tokens_a = self._recommendation_salient_tokens(text_a)
        tokens_b = self._recommendation_salient_tokens(text_b)
        if not tokens_a or not tokens_b:
            return 0.0
        overlap = len(set(tokens_a) & set(tokens_b))
        union = len(set(tokens_a) | set(tokens_b))
        lexical = overlap / union if union else 0.0
        frame_bonus = 0.0
        if raw_tokens_a and raw_tokens_b and raw_tokens_a[0] == raw_tokens_b[0]:
            frame_bonus = 0.15
        return min(1.0, lexical + frame_bonus)

    def _semantic_conflict_candidate(self, specialist_a: Dict[str, Any], specialist_b: Dict[str, Any]) -> bool:
        rec_a = specialist_a.get("recommendation")
        rec_b = specialist_b.get("recommendation")
        if not rec_a or not rec_b:
            return False

        norm_a = self._normalize_recommendation_text(rec_a)
        norm_b = self._normalize_recommendation_text(rec_b)
        if norm_a == norm_b:
            return False

        tokens_a = self._recommendation_salient_tokens(norm_a)
        tokens_b = self._recommendation_salient_tokens(norm_b)
        if not tokens_a or not tokens_b:
            return False
        raw_tokens_a = re.findall(r"[a-z0-9]+", norm_a)
        raw_tokens_b = re.findall(r"[a-z0-9]+", norm_b)

        similarity = self._recommendation_similarity(norm_a, norm_b)
        if similarity >= 0.45:
            return True

        choice_verbs = {
            "use", "choose", "select", "adopt", "prefer", "switch", "move", "keep",
            "avoid", "recommend", "build", "create", "set", "make",
        }
        if (
            raw_tokens_a
            and raw_tokens_b
            and raw_tokens_a[0] in choice_verbs
            and raw_tokens_b[0] == raw_tokens_a[0]
            and len(tokens_a) <= 3
            and len(tokens_b) <= 3
            and set(tokens_a) != set(tokens_b)
        ):
            return True

        return False

    def _collect_semantic_conflicts(self, specialists: Dict[str, dict]) -> List[Dict[str, Any]]:
        conflicts = []
        roles = list(specialists.keys())
        for i in range(len(roles)):
            for j in range(i + 1, len(roles)):
                spec_a = specialists[roles[i]]
                spec_b = specialists[roles[j]]
                if not self._semantic_conflict_candidate(spec_a, spec_b):
                    continue
                conflicts.append(
                    {
                        "kind": "semantic",
                        "metric": f"{spec_a.get('addresses_metric', 'unknown')}::{spec_b.get('addresses_metric', 'unknown')}",
                        "specialist_a": roles[i],
                        "specialist_b": roles[j],
                        "recommendation_a": spec_a.get("recommendation", ""),
                        "recommendation_b": spec_b.get("recommendation", ""),
                    }
                )
        return conflicts

    @staticmethod
    def _estimate_tokens(text: str) -> int:
        return max(1, len(str(text or "")) // 4)

    def _build_revision_record(
        self,
        *,
        loop: int,
        source: str,
        weakest: str,
        rationale: str,
        issues: List[str],
        blockers: List[dict],
        next_action: str,
        score: Optional[float] = None,
        return_to: Optional[str] = None,
    ) -> Dict[str, Any]:
        issues = [self._truncate_text(issue, 180) for issue in self._listify(issues)[:4]]
        blockers = [
            {
                "condition": self._normalize_text(blocker.get("condition", "")),
                "severity": self._normalize_text(blocker.get("severity", "medium")),
                "evidence": [self._truncate_text(item, 120) for item in self._listify(blocker.get("evidence"))[:2]],
            }
            for blocker in self._listify(blockers)
        ]
        record = {
            "loop": loop,
            "source": source,
            "weakest": self._normalize_text(weakest),
            "rationale": self._truncate_text(rationale, 260),
            "issues": issues,
            "blockers": blockers,
            "next_action": self._truncate_text(next_action, 200),
            "score": score,
            "return_to": return_to,
        }
        record["token_estimate"] = self._estimate_tokens(
            json.dumps(record, ensure_ascii=False, sort_keys=True)
        )
        return record

    def _summarize_revision_record(self, record: Dict[str, Any]) -> str:
        issue_text = "; ".join(record.get("issues", [])[:3]) or "none"
        blocker_text = "; ".join(
            f"{item.get('condition', '')} [{item.get('severity', 'medium')}]"
            for item in record.get("blockers", [])[:2]
            if item.get("condition")
        ) or "none"
        score_text = f"{record['score']}" if record.get("score") is not None else "n/a"
        return (
            f"Loop {record.get('loop')}: source={record.get('source')}; "
            f"weakest={record.get('weakest', 'unknown')}; score={score_text}; "
            f"issues={issue_text}; blockers={blocker_text}; next={record.get('next_action', '')}"
        )

    def _compress_revision_state(self, revision_state: Dict[str, Any]) -> None:
        records = revision_state.get("records", [])
        summary_parts = []

        while len(records) > self.config.revision_retention_records:
            oldest = records.pop(0)
            summary_parts.append(self._summarize_revision_record(oldest))

        if summary_parts:
            existing_summary = revision_state.get("summary", "")
            combined = "\n".join([part for part in [existing_summary, *summary_parts] if part]).strip()
            revision_state["summary"] = self._truncate_text(combined, self.config.revision_summary_limit)

        estimated_tokens = self._estimate_tokens(revision_state.get("base_context", "")) + self._estimate_tokens(revision_state.get("summary", ""))
        estimated_chars = len(str(revision_state.get("base_context", ""))) + len(str(revision_state.get("summary", "")))
        for record in records:
            estimated_tokens += int(record.get("token_estimate", 0))
            estimated_chars += int(record.get("token_estimate", 0)) * 4
        revision_state["token_estimate"] = estimated_tokens
        revision_state["char_estimate"] = estimated_chars

        if revision_state["char_estimate"] > self.config.revision_context_char_limit:
            while len(records) > 1 and revision_state["char_estimate"] > self.config.revision_context_char_limit:
                oldest = records.pop(0)
                summary_parts = [revision_state.get("summary", ""), self._summarize_revision_record(oldest)]
                revision_state["summary"] = self._truncate_text("\n".join(part for part in summary_parts if part), self.config.revision_summary_limit)
                estimated_tokens = self._estimate_tokens(revision_state.get("base_context", "")) + self._estimate_tokens(revision_state.get("summary", ""))
                estimated_chars = len(str(revision_state.get("base_context", ""))) + len(str(revision_state.get("summary", "")))
                for record in records:
                    estimated_tokens += int(record.get("token_estimate", 0))
                    estimated_chars += int(record.get("token_estimate", 0)) * 4
                revision_state["token_estimate"] = estimated_tokens
                revision_state["char_estimate"] = estimated_chars

    def _build_revision_context(self, revision_state: Dict[str, Any]) -> str:
        parts = [f"BASE CONTEXT:\n{revision_state.get('base_context', '')}"]
        if revision_state.get("summary"):
            parts.append(f"COMPRESSED REVISION MEMORY:\n{revision_state['summary']}")
        if revision_state.get("records"):
            recent_lines = []
            for record in revision_state["records"]:
                recent_lines.append(
                    f"- Loop {record.get('loop')}: source={record.get('source')} | "
                    f"weakest={record.get('weakest', 'unknown')} | "
                    f"next={record.get('next_action', '')}"
                )
            parts.append("RECENT REVISION LOOPS:\n" + "\n".join(recent_lines))
        return self._truncate_text("\n\n".join(parts), self.config.revision_context_char_limit)

    # ----- WORKFLOW STEPS -----
    async def _triage(self, task: str) -> bool:
        """Triage gate: determine if full pipeline needed."""
        res, _, _ = await self.llm.call(
            self.config.models["specialist"], 
            self._TRIAGE_SYS, 
            task, 
            json_mode=True,
            role="orchestrator"
        )
        self.telemetry["task_complexity"] = "full_pipeline" if res["needs_multi_agent"] else "fast_path"
        logger.info(f"Triage: {res['reason']} -> {'full pipeline' if res['needs_multi_agent'] else 'fast path'}")
        return res["needs_multi_agent"]

    async def _plan(self, task: str, context: str) -> dict:
        """Create execution plan with metrics contract."""
        memo_summary = self._build_memory_summary(role="planner")
        prompt = f"TASK: {task}\n\nCONTEXT: {context}\n\nPREVIOUS DECISIONS: {memo_summary}"
        res, _, _ = await self.llm.call(
            self.config.models["planner"], 
            self._PLANNER_SYS, 
            prompt, 
            json_mode=True,
            role="planner"
        )
        # Enforce specialist cap
        if len(res.get("required_specialists", [])) > 3:
            res["required_specialists"] = res["required_specialists"][:3]
            logger.warning("Capped specialists to 3 per task")
        return res

    async def _run_specialists(self, plan: dict, context: str) -> Dict[str, dict]:
        """Spawn specialists concurrently with timeout and memory injection."""
        roles = plan.get("required_specialists", [])
        if not roles:
            return {}
            
        self.telemetry["agents_spawned"].extend([f"specialist_{r.replace(' ', '_')}" for r in roles])
        logger.info(f"Spawning {len(roles)} specialists concurrently")
        
        # Inject imported memory and recent decisions into context
        memo_summary = self._build_memory_summary(role="specialist")
        
        async def _worker(role: str) -> Tuple[str, Any]:
            prompt = f"""ROLE: {role}
PLAN: {json.dumps(plan, indent=2)}
CONTEXT: {context}
PREVIOUSLY RESOLVED METRICS: {memo_summary}

Return structured JSON per your system prompt. If you see a conflict with previous decisions, flag it in your findings."""
            
            try:
                res, _, _ = await asyncio.wait_for(
                    self.llm.call(
                        self.config.models["specialist"], 
                        self._SPECIALIST_SYS, 
                        prompt, 
                        json_mode=True,
                        role="specialist"
                    ),
                    timeout=self.config.timeout_ms / 1000
                )
                # Record decision in memory
                if "addresses_metric" in res and "recommendation" in res:
                    confidence_val = 0.9 if res.get("confidence") == "high" else (0.6 if res.get("confidence") == "medium" else 0.3)
                    self.memory.record(
                        agent=role,
                        metric=res.get("addresses_metric", "unknown"),
                        recommendation=res["recommendation"],
                        confidence=confidence_val,
                        metrics_impact=res.get("metrics_impact", "neutral")
                    )
                return role, res
            except asyncio.TimeoutError:
                logger.warning(f"Specialist {role} timed out after {self.config.timeout_ms}ms")
                return role, {"error": "timeout", "confidence": "low", "findings": "Analysis incomplete due to timeout"}
            except Exception as e:
                logger.error(f"Specialist {role} failed: {e}")
                return role, {"error": str(e), "confidence": "low", "findings": f"Failed: {str(e)[:100]}"}

        tasks = [_worker(r) for r in roles]
        results = await asyncio.gather(*tasks, return_exceptions=True)
        
        output = {}
        for item in results:
            if isinstance(item, Exception):
                logger.error(f"Worker exception: {item}")
                continue
            role, data = item
            output[role] = data
        return output

    async def _resolve_conflicts(self, plan: dict, specialists: Dict[str, dict]) -> Dict[str, dict]:
        """Explicit conflict resolution when specialists disagree."""
        # Identify conflicts using memory system
        conflicts = []
        roles = list(specialists.keys())
        
        for i in range(len(roles)):
            for j in range(i+1, len(roles)):
                spec_a, spec_b = specialists[roles[i]], specialists[roles[j]]
                metric_a = spec_a.get("addresses_metric")
                metric_b = spec_b.get("addresses_metric")
                
                # Same metric, different recommendations = conflict
                if metric_a and metric_b and metric_a == metric_b:
                    if spec_a.get("recommendation") != spec_b.get("recommendation"):
                        conflicts.append({
                            "kind": "metric",
                            "metric": metric_a,
                            "specialist_a": roles[i],
                            "recommendation_a": spec_a["recommendation"],
                            "specialist_b": roles[j],
                            "recommendation_b": spec_b["recommendation"]
                        })

        conflicts.extend(self._collect_semantic_conflicts(specialists))
        
        if not conflicts:
            return specialists
        
        logger.info(f"Resolving {len(conflicts)} conflict(s)")
        self.telemetry["conflicts_resolved"] = len(conflicts)
        
        # Resolve each conflict
        for conflict in conflicts:
            prompt = f"""CONFLICT TO RESOLVE:
Metric: {conflict['metric']}
Option A ({conflict['specialist_a']}): {conflict['recommendation_a']}
Option B ({conflict['specialist_b']}): {conflict['recommendation_b']}

PLAN GOAL: {plan.get('goal', 'Unknown')}
SUCCESS METRICS: {json.dumps(plan.get('success_metrics', []), indent=2)}

Choose the best path forward."""
            
            resolution, _, _ = await self.llm.call(
                self.config.models["orchestrator"],
                self._CONFLICT_RESOLVER_SYS,
                prompt,
                json_mode=True,
                role="orchestrator"
            )
            
            # Apply resolution by overriding the chosen specialist's output
            if resolution.get("resolution") == "choose_first":
                chosen_role = conflict['specialist_a']
                other_role = conflict['specialist_b']
                specialists[chosen_role]["conflict_resolution"] = "chosen"
                specialists[other_role]["overridden"] = True
                specialists[other_role]["original_recommendation"] = conflict['recommendation_b']
                specialists[other_role]["recommendation"] = conflict['recommendation_a']
                logger.info(f"Resolved conflict on '{conflict['metric']}': chose {chosen_role}")
                
            elif resolution.get("resolution") == "choose_second":
                chosen_role = conflict['specialist_b']
                other_role = conflict['specialist_a']
                specialists[chosen_role]["conflict_resolution"] = "chosen"
                specialists[other_role]["overridden"] = True
                specialists[other_role]["recommendation"] = conflict['recommendation_b']
                
            elif resolution.get("resolution") == "synthesize":
                # Create synthetic recommendation
                for role in [conflict['specialist_a'], conflict['specialist_b']]:
                    specialists[role]["synthesized"] = resolution.get("chosen_recommendation", conflict['recommendation_a'])
                    specialists[role]["recommendation"] = resolution.get("chosen_recommendation", conflict['recommendation_a'])
                    
        return specialists

    async def _validate(self, plan: dict, specialists: Dict[str, dict]) -> dict:
        """Validate against metrics and consistency."""
        # Get consistency report from memory
        consistency_issues = []
        for role, data in specialists.items():
            metric = data.get("addresses_metric")
            rec = data.get("recommendation")
            if metric and rec:
                conflicts = self.memory.check_consistency(metric, rec)
                consistency_issues.extend(conflicts)
        for fact in self.memory.imported_facts:
            open_conflicts = int(fact.get("open_conflict_count", 0) or 0)
            if open_conflicts:
                consistency_issues.append(
                    "CONFLICT: sqlite_memory has "
                    f"{open_conflicts} open persistent contradiction(s) for fact "
                    f"'{fact.get('key', '')}' ({fact.get('class', '')})"
                )
        
        prompt = f"""PLAN METRICS: {json.dumps(plan['success_metrics'], indent=2)}
FAIL CONDITIONS: {json.dumps(plan['failure_conditions'], indent=2)}
SPECIALIST OUTPUTS: {json.dumps(specialists, indent=2)}
MEMORY SUMMARY: {self._build_memory_summary(role="validator")}
CONSISTENCY ISSUES FOUND: {json.dumps(consistency_issues, indent=2)}

Return structured metric_results and failure_results for the plan metrics and failure conditions."""
        
        res, _, _ = await self.llm.call(
            self.config.models["validator"], 
            self._VALIDATOR_SYS, 
            prompt, 
            json_mode=True,
            role="validator"
        )
        
        # Add consistency issues to validation output
        if consistency_issues:
            res["consistency_conflicts"] = consistency_issues
            if not res.get("issues"):
                res["issues"] = []
            res["issues"].extend(consistency_issues)

        res.setdefault("metric_results", [])
        res.setdefault("failure_results", [])
            
        return res

    async def _judge(self, plan: dict, specialists: Dict[str, dict], validation: dict) -> Tuple[float, dict]:
        """Score output with deterministic weighted calculation."""
        prompt = f"""PLAN METRICS: {json.dumps(plan['success_metrics'], indent=2)}
SPECIALIST OUTPUTS: {json.dumps(specialists, indent=2)}
VALIDATION REPORT: {json.dumps(validation, indent=2)}

Return structured metric_results, failure_results and ready_to_deliver alongside the score breakdown."""
        
        res, _, _ = await self.llm.call(
            self.config.models["judge"], 
            self._JUDGE_SYS, 
            prompt, 
            json_mode=True,
            role="judge"
        )
        
        # Programmatic weighted scoring (deterministic)
        weights = {
            "Metric_Coverage": 1.2,
            "Correctness": 1.2, 
            "Risk_Control": 1.2,
            "Usefulness": 1.2,
            "Simplicity": 0.8,
            "Clarity": 0.6
        }
        
        scores = res.get("scores", {})
        total_weight = sum(weights.values())
        final_score = sum(scores.get(k, 0) * v for k, v in weights.items()) / total_weight
        final_score = round(final_score, 2)
        
        metric_results = self._build_metric_results(plan, validation, res)
        failure_results = self._build_failure_results(validation, res)
        ready_to_deliver = self._derive_ready_to_deliver(final_score, validation, metric_results, failure_results)

        res["metric_results"] = metric_results
        res["failure_results"] = failure_results
        res["final_weighted_score"] = final_score
        res["ready_to_deliver"] = ready_to_deliver
        
        return final_score, res

    async def _synthesize(self, plan: dict, specialists: Dict[str, dict], validation: dict, judge_report: dict) -> str:
        """Orchestrator synthesis with memory awareness."""
        prompt = f"""PLAN: {json.dumps(plan, indent=2)}
SPECIALIST OUTPUTS: {json.dumps(specialists, indent=2)}
VALIDATION: {json.dumps(validation, indent=2)}
JUDGE REPORT: {json.dumps(judge_report, indent=2)}
RESOLVED METRICS: {self._build_memory_summary(role="orchestrator")}

Synthesize a final answer following Orchestrator standards."""
        
        res, _, _ = await self.llm.call(
            self.config.models["orchestrator"], 
            self._ORCH_SYS, 
            prompt, 
            json_mode=False,
            role="orchestrator"
        )
        return res

    async def _fast_path(self, task: str, context: str) -> str:
        """Direct execution for simple tasks."""
        prompt = f"TASK: {task}\nCONTEXT: {context}\nBe direct, concise, and accurate."
        res, _, _ = await self.llm.call(
            self.config.models["specialist"],
            "You are a direct assistant. Provide accurate, actionable answers without unnecessary detail.",
            prompt,
            json_mode=False,
            role="specialist"
        )
        return res

    # ----- MAIN RUNNER -----
    async def run(self, task: str, context: str = "") -> dict:
        """Execute the complete multi-agent pipeline."""
        start = time.time()
        logger.info(f"▶ Codex received task: {task[:80]}...")
        
        # Reset memory for new task
        self.memory = AgentMemory()
        
        # Triage
        if not await self._triage(task):
            final_output = await self._fast_path(task, context)
            self._finalize(start)
            return {
                "output": final_output,
                "telemetry": self.telemetry if self.config.log_metrics else None
            }
        
        # Full pipeline
        await self._load_persistent_memory(task, context)
        current_context = context
        revision_state = {
            "base_context": context,
            "summary": "",
            "records": [],
            "token_estimate": self._estimate_tokens(context),
        }
        revision_count = 0
        plan = await self._plan(task, current_context)
        self.plan_cache = plan
        
        final_output = None
        judge_report = None
        
        while revision_count <= self.config.max_revisions:
            self.telemetry["revision_loops_used"] = revision_count
            
            # Run specialists
            specialists = await self._run_specialists(plan, current_context)
            
            # Resolve conflicts
            specialists = await self._resolve_conflicts(plan, specialists)
            
            # Validate
            validation = await self._validate(plan, specialists)
            
            # Check for hard fail from validation
            if not validation.get("is_valid", True) and validation.get("return_to") in ["planner", "specialist"]:
                logger.info(f"⚠ Validation failed. Returning to {validation['return_to']}")
                revision_state["records"].append(self._build_revision_record(
                    loop=revision_count + 1,
                    source=REVISION_SOURCE_VALIDATION,
                    weakest=validation.get("return_to", "specialist"),
                    rationale=validation.get("summary", ""),
                    issues=self._listify(validation.get("issues", [])),
                    blockers=self._listify(validation.get("failure_results", [])),
                    next_action=f"Address validation issues and return to {validation.get('return_to', 'specialist')}",
                    return_to=validation.get("return_to"),
                ))
                self._compress_revision_state(revision_state)
                current_context = self._build_revision_context(revision_state)
                self.telemetry["revision_context_chars"] = len(current_context)
                revision_count += 1
                continue
            
            # Judge
            score, judge_report = await self._judge(plan, specialists, validation)
            self.telemetry["final_judge_score"] = score
            self.telemetry["success_metric_results"] = judge_report.get("metric_results", [])
            self.telemetry["success_metrics_met"] = [
                metric_result["metric"]
                for metric_result in self.telemetry["success_metric_results"]
                if metric_result.get("status") == "met"
            ]
            self.telemetry["success_metrics_unmet"] = [
                metric_result["metric"]
                for metric_result in self.telemetry["success_metric_results"]
                if metric_result.get("status") == "unmet"
            ]
            
            self.telemetry["failure_results"] = judge_report.get("failure_results", [])
            self.telemetry["failure_conditions_triggered"] = [
                failure_result["condition"]
                for failure_result in self.telemetry["failure_results"]
                if failure_result.get("triggered")
            ]
            failure_triggered = bool(self.telemetry["failure_conditions_triggered"])
            hard_failure = self._has_hard_failure(self.telemetry["failure_results"], score)
            self.telemetry["ready_to_deliver"] = bool(judge_report.get("ready_to_deliver"))
            self.telemetry["hard_fail"] = score < 6.0 or hard_failure
            hard_fail_reasons = []
            if score < 6.0:
                hard_fail_reasons.append("score_below_threshold")
            if hard_failure:
                hard_fail_reasons.append(self._format_failure_blockers(self.telemetry["failure_conditions_triggered"]))
            self.telemetry["hard_fail_reason"] = ", ".join(hard_fail_reasons)
            
            # Hard fail
            if self.telemetry["hard_fail"]:
                logger.error(f"❌ Hard fail - Score: {score}, Failure triggered: {failure_triggered}")
                final_output = f"""## ❌ Quality Threshold Not Met

**Score:** {score}/10
**Blockers:** {self.telemetry['hard_fail_reason'] or 'Score below minimum threshold'}

**Judge Rationale:** {judge_report.get('rationale', 'No rationale provided')}

**Resolution:** Please refine the task requirements or provide additional context, then retry."""
                self._finalize(start)
                return {
                    "output": final_output,
                    "judge": judge_report,
                    "telemetry": self.telemetry if self.config.log_metrics else None
                }
            
            # Pass threshold
            if judge_report.get("ready_to_deliver"):
                logger.info(f"✅ Judge score {score:.1f} passed. Synthesizing...")
                final_output = await self._synthesize(plan, specialists, validation, judge_report)
                self._persist_session_memory(
                    task=task,
                    context=context,
                    specialists=specialists,
                    validation=validation,
                    judge_report=judge_report,
                )
                self._finalize(start)
                return {
                    "output": final_output,
                    "judge": judge_report,
                    "telemetry": self.telemetry if self.config.log_metrics else None
                }
            
            # Revision loop for 6.0-7.9
            logger.info(f"🔄 Score {score:.1f} below 7.0. Revision {revision_count + 1}/{self.config.max_revisions}")
            weakest = judge_report.get('weakest_criterion', 'Metric_Coverage')
            revision_state["records"].append(self._build_revision_record(
                loop=revision_count + 1,
                source=REVISION_SOURCE_JUDGE,
                weakest=weakest,
                rationale=judge_report.get('rationale', ''),
                issues=self._listify(validation.get('issues', [])),
                blockers=self._listify(judge_report.get('failure_results', [])),
                next_action=f"Focus on {weakest} and resolve the remaining blockers",
                score=score,
                return_to="specialist",
            ))
            self._compress_revision_state(revision_state)
            current_context = self._build_revision_context(revision_state)
            self.telemetry["revision_context_chars"] = len(current_context)
            revision_count += 1
        
        # Exhausted revision loops
        logger.warning(f"⚠ Exhausted {self.config.max_revisions} revision loops. Score: {score}")
        if not final_output:
            final_output = f"""## ⚠️ Partially Complete

Maximum revision loops ({self.config.max_revisions}) exhausted.

**Final Score:** {score}/10
**Status:** {'Ready for review' if score >= 6.0 else 'Requires refinement'}

**Unresolved Issues:** {validation.get('issues', ['None documented'])[:3]}

**Next Steps:** Review the analysis below and provide additional guidance for a complete resolution."""
            
            # Try one final synthesis even if score was low
            if specialists and plan:
                final_output = await self._synthesize(plan, specialists, validation, judge_report or {})

        if judge_report and not self.telemetry.get("hard_fail"):
            self._persist_session_memory(
                task=task,
                context=context,
                specialists=specialists if "specialists" in locals() else {},
                validation=validation if "validation" in locals() else {},
                judge_report=judge_report,
            )
        
        self._finalize(start)
        return {
            "output": final_output,
            "judge": judge_report,
            "telemetry": self.telemetry if self.config.log_metrics else None
        }

    def _finalize(self, start: float):
        """Finalize telemetry with token breakdown."""
        elapsed = (time.time() - start) * 1000
        self.telemetry["wall_clock_ms"] = round(elapsed)
        self.telemetry["token_breakdown"] = self.llm.token_usage.copy()
        
        total_tokens = sum(
            v["prompt"] + v["completion"] 
            for v in self.llm.token_usage.values()
        )
        self.telemetry["estimated_tokens"] = total_tokens
        
        if self.config.log_metrics:
            logger.info(f"📊 Telemetry: {self.telemetry['final_judge_score']:.1f} score, "
                       f"{total_tokens} tokens, {elapsed:.0f}ms")

# -----------------------------------------------------------------------------
# CLI ENTRY
# -----------------------------------------------------------------------------
async def main():
    import argparse
    parser = argparse.ArgumentParser(
        description="Codex Desktop v2.0 — Expert Multi-Agent Operating System",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  python codex.py "Design a cost-optimized AWS architecture for 10k DAU"
  python codex.py "Review this code for security issues" --context "Python 3.11, FastAPI"
  python codex.py "Write a product spec for a calorie tracking app" --verbose
        """
    )
    parser.add_argument("task", help="Task description")
    parser.add_argument("--context", default="", help="Optional context/constraints")
    parser.add_argument("--verbose", "-v", action="store_true", help="Enable debug logging")
    args = parser.parse_args()
    
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    
    engine = CodexEngine()
    result = await engine.run(args.task, args.context)
    
    print("\n" + "=" * 60)
    print("CODEX OUTPUT")
    print("=" * 60)
    print(result["output"])
    print("=" * 60)
    
    if result.get("telemetry"):
        print("\n📊 TELEMETRY")
        print("-" * 40)
        tele = result["telemetry"]
        print(f"Complexity: {tele['task_complexity']}")
        print(f"Agents: {', '.join(tele['agents_spawned']) if tele['agents_spawned'] else 'none'}")
        print(f"Revisions: {tele['revision_loops_used']}")
        print(f"Final Score: {tele['final_judge_score']}/10")
        print(f"Conflicts Resolved: {tele.get('conflicts_resolved', 0)}")
        print(f"Tokens: {tele['estimated_tokens']}")
        print(f"Duration: {tele['wall_clock_ms']}ms")
        
        if tele.get('token_breakdown'):
            print("\nToken Breakdown by Role:")
            for role, tokens in tele['token_breakdown'].items():
                total = tokens['prompt'] + tokens['completion']
                if total > 0:
                    print(f"  {role}: {total} tokens (prompt: {tokens['prompt']}, comp: {tokens['completion']})")

if __name__ == "__main__":
    asyncio.run(main())
