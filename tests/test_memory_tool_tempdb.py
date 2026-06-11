import importlib.util
import importlib.util
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, timezone


PROJECT_ROOT = Path(__file__).resolve().parents[1]
MEMORY_TOOL_PATH = PROJECT_ROOT / "skills" / "sqlite_proj_memory_skill" / "memory_tool.py"


def _load_memory_tool():
    spec = importlib.util.spec_from_file_location("memory_tool_test_module", MEMORY_TOOL_PATH)
    module = importlib.util.module_from_spec(spec)
    assert spec.loader is not None
    spec.loader.exec_module(module)
    return module


memory_tool = _load_memory_tool()
MemoryBrain = memory_tool.MemoryBrain


def _make_fact(
    *,
    fact_id: str,
    key: str,
    fact_class: str,
    recommendation: str,
    confidence: int,
    importance: int,
    metadata: dict,
    ttl_days: int = 365,
    created_at: str | None = None,
    updated_at: str | None = None,
):
    fact = {
        "id": fact_id,
        "key": key,
        "class": fact_class,
        "value": {"recommendation": recommendation},
        "confidence": confidence,
        "importance": importance,
        "metadata": metadata,
        "ttl_days": ttl_days,
    }
    if created_at is not None:
        fact["created_at"] = created_at
    if updated_at is not None:
        fact["updated_at"] = updated_at
    return fact


class MemoryToolTempDbTests(unittest.TestCase):
    def _brain_in_tempdir(self):
        tmpdir = tempfile.TemporaryDirectory()
        db_path = Path(tmpdir.name) / "replyready-memory.db"
        brain = MemoryBrain(str(db_path))
        return tmpdir, brain, db_path

    def test_write_and_read_round_trip(self):
        tmpdir, brain, db_path = self._brain_in_tempdir()
        try:
            self.assertNotEqual(db_path.resolve(), memory_tool.DEFAULT_DB_PATH.resolve())

            result = brain.write(
                {
                    "event": {
                        "content": "Booking and pricing guidance for ReplyReady",
                        "source": "unit-test",
                        "event_type": "technical_note",
                        "metadata": {"scope": "replyready"},
                    },
                    "facts": [
                        _make_fact(
                            fact_id="booking-path",
                            key="booking_path",
                            fact_class="technical_decision",
                            recommendation="Use Cal.com booking links",
                            confidence=95,
                            importance=95,
                            metadata={
                                "scope": "replyready",
                                "helpful_for": ["planner", "booking"],
                                "entity_id": "sales-flow",
                                "source_system": "replyready",
                            },
                        ),
                        _make_fact(
                            fact_id="booking-copy",
                            key="booking_copy",
                            fact_class="technical_decision",
                            recommendation="Use a short booking CTA",
                            confidence=75,
                            importance=70,
                            metadata={
                                "scope": "replyready",
                                "helpful_for": ["booking"],
                                "entity_id": "sales-flow",
                                "source_system": "replyready",
                            },
                        ),
                    ],
                }
            )

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["fact_results"][0]["action"], "inserted")
            self.assertEqual(result["fact_results"][1]["action"], "inserted")

            exact = brain.read({"key": "booking_path", "class": "technical_decision", "limit": 5})
            self.assertEqual(exact["count"], 1)
            self.assertEqual(exact["facts"][0]["key"], "booking_path")
            self.assertEqual(exact["facts"][0]["evidence"], "Booking and pricing guidance for ReplyReady")

            ranked = brain.read({"query": "booking", "class": "technical_decision", "limit": 5})
            self.assertEqual(ranked["count"], 2)
            self.assertEqual(ranked["facts"][0]["key"], "booking_path")
            self.assertEqual(ranked["facts"][1]["key"], "booking_copy")
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_schema_version_guard_survives_repeated_init(self):
        tmpdir, brain, db_path = self._brain_in_tempdir()
        try:
            version_row = brain.conn.execute(
                "SELECT value FROM schema_meta WHERE key = 'schema_version'"
            ).fetchone()
            self.assertIsNotNone(version_row)
            self.assertEqual(int(version_row["value"]), memory_tool.SCHEMA_VERSION)
            self.assertEqual(brain._schema_version(), memory_tool.SCHEMA_VERSION)
        finally:
            brain.close()

        brain2 = MemoryBrain(str(db_path))
        try:
            self.assertEqual(brain2._schema_version(), memory_tool.SCHEMA_VERSION)
            columns = {
                row["name"]
                for row in brain2.conn.execute("PRAGMA table_info(memory_facts)").fetchall()
            }
            self.assertIn("ttl_days", columns)
            self.assertIn("archived", columns)
        finally:
            brain2.close()
            tmpdir.cleanup()

    def test_duplicate_scoped_identity_updates_skips_and_distinguishes_scope(self):
        tmpdir, brain, _ = self._brain_in_tempdir()
        try:
            canonical = {
                "event": {
                    "content": "Pricing rule for ReplyReady",
                    "source": "unit-test",
                    "event_type": "business_note",
                },
                "facts": [
                    _make_fact(
                        fact_id="pricing-canonical",
                        key="pricing_package",
                        fact_class="business_fact",
                        recommendation="Use bundled package pricing",
                        confidence=90,
                        importance=80,
                        metadata={
                            "scope": "replyready",
                            "entity_id": "clinic-1",
                            "source_system": "crm",
                        },
                    )
                ],
            }
            first = brain.write(canonical)
            self.assertEqual(first["fact_results"][0]["action"], "inserted")

            lower_confidence = brain.write(
                {
                    "event": {
                        "content": "Lower confidence duplicate",
                        "source": "unit-test",
                        "event_type": "business_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="pricing-lower",
                            key="pricing_package",
                            fact_class="business_fact",
                            recommendation="Use bundled package pricing",
                            confidence=70,
                            importance=95,
                            metadata={
                                "scope": "replyready",
                                "entity_id": "clinic-1",
                                "source_system": "crm",
                            },
                        )
                    ],
                }
            )
            self.assertEqual(lower_confidence["fact_results"][0]["action"], "skipped")

            higher_confidence = brain.write(
                {
                    "event": {
                        "content": "Higher confidence replacement",
                        "source": "unit-test",
                        "event_type": "business_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="pricing-update",
                            key="pricing_package",
                            fact_class="business_fact",
                            recommendation="Use premium package pricing",
                            confidence=95,
                            importance=85,
                            metadata={
                                "scope": "replyready",
                                "entity_id": "clinic-1",
                                "source_system": "crm",
                            },
                        )
                    ],
                }
            )
            self.assertEqual(higher_confidence["fact_results"][0]["action"], "updated")

            other_scope = brain.write(
                {
                    "event": {
                        "content": "Scoped variant for another project",
                        "source": "unit-test",
                        "event_type": "business_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="pricing-other-scope",
                            key="pricing_package",
                            fact_class="business_fact",
                            recommendation="Use other project pricing",
                            confidence=88,
                            importance=82,
                            metadata={
                                "scope": "other-project",
                                "entity_id": "clinic-1",
                                "source_system": "crm",
                            },
                        )
                    ],
                }
            )
            self.assertEqual(other_scope["fact_results"][0]["action"], "inserted")

            scoped = brain.read(
                {
                    "key": "pricing_package",
                    "class": "business_fact",
                    "scope": "replyready",
                    "entity_id": "clinic-1",
                    "source_system": "crm",
                    "limit": 5,
                }
            )
            self.assertEqual(scoped["count"], 1)
            self.assertEqual(scoped["facts"][0]["value"]["recommendation"], "Use premium package pricing")

            all_scopes = brain.read({"key": "pricing_package", "class": "business_fact", "limit": 5})
            self.assertEqual(all_scopes["count"], 2)

            self.assertEqual(higher_confidence["fact_results"][0]["fact_id"], first["fact_results"][0]["fact_id"])
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_write_reports_invalid_fact_results_without_breaking_valid_writes(self):
        tmpdir, brain, _ = self._brain_in_tempdir()
        try:
            result = brain.write(
                {
                    "event": {
                        "content": "Mixed valid and invalid facts",
                        "source": "unit-test",
                        "event_type": "technical_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="valid-fact",
                            key="valid_fact",
                            fact_class="technical_decision",
                            recommendation="Use the valid record",
                            confidence=91,
                            importance=90,
                            metadata={"scope": "replyready"},
                        ),
                        "not-a-fact-object",
                        {
                            "class": "technical_decision",
                            "value": {"recommendation": "Missing key"},
                            "metadata": {"scope": "replyready"},
                        },
                    ],
                }
            )

            self.assertEqual(result["status"], "success")
            actions = [item["action"] for item in result["fact_results"]]
            self.assertEqual(actions, ["invalid", "invalid", "inserted"])
            self.assertIn("warnings", result)
            self.assertEqual(len(result["warnings"]["invalid_facts"]), 2)
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_graph_cleanup_and_archived_facts_are_excluded(self):
        tmpdir, brain, db_path = self._brain_in_tempdir()
        try:
            active = brain.write(
                {
                    "event": {
                        "content": "Active graph relation",
                        "source": "unit-test",
                        "event_type": "technical_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="active-root",
                            key="active_root",
                            fact_class="technical_decision",
                            recommendation="Use the active root",
                            confidence=95,
                            importance=95,
                            metadata={"scope": "replyready"},
                        ),
                        _make_fact(
                            fact_id="active-child",
                            key="active_child",
                            fact_class="technical_decision",
                            recommendation="Use the active child",
                            confidence=90,
                            importance=90,
                            metadata={"scope": "replyready"},
                        ),
                    ],
                    "links": [
                        {"from_id": "active-root", "to_id": "active-child", "relation": "depends_on", "strength": 80}
                    ],
                }
            )
            self.assertEqual(active["status"], "success")

            active_graph = brain.graph({"entity_id": "active-root", "depth": 2})
            self.assertEqual(active_graph["status"], "success")
            self.assertEqual(active_graph["links"], [{"from": "active-root", "to": "active-child", "relation": "depends_on", "strength": 80}])

            expired = brain.write(
                {
                    "event": {
                        "content": "Expired graph relation",
                        "source": "unit-test",
                        "event_type": "technical_note",
                        "created_at": "2020-01-01 00:00:00",
                        "updated_at": "2020-01-01 00:00:00",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="expired-root",
                            key="expired_root",
                            fact_class="technical_decision",
                            recommendation="Use the expired root",
                            confidence=95,
                            importance=95,
                            metadata={"scope": "replyready"},
                            ttl_days=1,
                            created_at="2020-01-01 00:00:00",
                            updated_at="2020-01-01 00:00:00",
                        ),
                        _make_fact(
                            fact_id="expired-child",
                            key="expired_child",
                            fact_class="technical_decision",
                            recommendation="Use the expired child",
                            confidence=90,
                            importance=90,
                            metadata={"scope": "replyready"},
                            ttl_days=1,
                            created_at="2020-01-01 00:00:00",
                            updated_at="2020-01-01 00:00:00",
                        ),
                    ],
                    "links": [
                        {"from_id": "expired-root", "to_id": "expired-child", "relation": "related_to", "strength": 70}
                    ],
                }
            )
            self.assertEqual(expired["status"], "success")

            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "UPDATE memory_facts SET created_at = ?, updated_at = ? WHERE id IN (?, ?)",
                    (
                        "2020-01-01 00:00:00",
                        "2020-01-01 00:00:00",
                        "expired-root",
                        "expired-child",
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            expired_graph_before = brain.graph({"entity_id": "expired-root", "depth": 2})
            self.assertEqual(len(expired_graph_before["links"]), 1)

            cleanup = brain.cleanup()
            self.assertEqual(cleanup["status"], "success")
            self.assertEqual(cleanup["archived_count"], 2)

            expired_read = brain.read({"key": "expired_root", "class": "technical_decision", "limit": 5})
            self.assertEqual(expired_read["count"], 0)

            expired_graph_after = brain.graph({"entity_id": "expired-root", "depth": 2})
            self.assertEqual(expired_graph_after["links"], [])

            active_graph_after = brain.graph({"entity_id": "active-root", "depth": 2})
            self.assertEqual(
                active_graph_after["links"],
                [{"from": "active-root", "to": "active-child", "relation": "depends_on", "strength": 80}],
            )
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_cleanup_uses_updated_at_for_ttl_reset(self):
        tmpdir, brain, db_path = self._brain_in_tempdir()
        try:
            brain.write(
                {
                    "event": {
                        "content": "Recently refreshed fact",
                        "source": "unit-test",
                        "event_type": "technical_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="refreshed-fact",
                            key="refreshed_fact",
                            fact_class="technical_decision",
                            recommendation="Use the refreshed fact",
                            confidence=95,
                            importance=95,
                            metadata={"scope": "replyready"},
                            ttl_days=1,
                        )
                    ],
                }
            )

            conn = sqlite3.connect(db_path)
            try:
                conn.execute(
                    "UPDATE memory_facts SET created_at = ?, updated_at = ? WHERE id = ?",
                    (
                        "2020-01-01 00:00:00",
                        datetime.now(timezone.utc).isoformat(),
                        "refreshed-fact",
                    ),
                )
                conn.commit()
            finally:
                conn.close()

            cleanup = brain.cleanup()
            self.assertEqual(cleanup["status"], "success")
            self.assertEqual(cleanup["archived_count"], 0)

            refreshed = brain.read({"key": "refreshed_fact", "class": "technical_decision", "limit": 5})
            self.assertEqual(refreshed["count"], 1)
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_fts_phrase_queries_preserve_quoted_phrases(self):
        tmpdir, brain, db_path = self._brain_in_tempdir()
        try:
            self.assertEqual(
                brain._sanitize_fts_query('"Cal.com booking links" pricing'),
                '"Cal com booking links" pricing',
            )

            brain.write(
                {
                    "event": {
                        "content": "Quoted phrase search seed",
                        "source": "unit-test",
                        "event_type": "technical_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="phrase-match",
                            key="phrase_match",
                            fact_class="technical_decision",
                            recommendation="Use Cal.com booking links for bookings",
                            confidence=95,
                            importance=95,
                            metadata={"scope": "replyready"},
                        ),
                        _make_fact(
                            fact_id="phrase-no-match",
                            key="phrase_no_match",
                            fact_class="technical_decision",
                            recommendation="Use a different booking vendor",
                            confidence=90,
                            importance=90,
                            metadata={"scope": "replyready"},
                        ),
                    ],
                }
            )

            exact_phrase = brain.read(
                {
                    "query": '"Cal.com booking links"',
                    "class": "technical_decision",
                    "limit": 5,
                }
            )
            self.assertEqual(exact_phrase["count"], 1)
            self.assertEqual(exact_phrase["facts"][0]["key"], "phrase_match")
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_query_any_sanitizes_malformed_fts_terms(self):
        tmpdir, brain, _ = self._brain_in_tempdir()
        try:
            brain.write(
                {
                    "event": {
                        "content": "Malformed query_any search seed",
                        "source": "unit-test",
                        "event_type": "technical_note",
                    },
                    "facts": [
                        _make_fact(
                            fact_id="query-any-match",
                            key="query_any_match",
                            fact_class="technical_decision",
                            recommendation="Use Cal.com booking links for pricing conversations",
                            confidence=95,
                            importance=95,
                            metadata={"scope": "replyready"},
                        ),
                    ],
                }
            )

            result = brain.read(
                {
                    "query_any": ['booking OR "bad', "Cal.com (pricing):*"],
                    "class": "technical_decision",
                    "limit": 5,
                }
            )

            self.assertEqual(result["status"], "success")
            self.assertEqual(result["count"], 1)
            self.assertEqual(result["facts"][0]["key"], "query_any_match")
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_fact_versions_and_resolved_supersede_on_higher_confidence_update(self):
        tmpdir, brain, _ = self._brain_in_tempdir()
        try:
            first = brain.write(
                {
                    "event": {"content": "Initial memory rule", "source": "unit-test", "event_type": "technical_note"},
                    "facts": [
                        _make_fact(
                            fact_id="memory-rule",
                            key="memory_rule",
                            fact_class="technical_decision",
                            recommendation="Use simple scoring",
                            confidence=85,
                            importance=80,
                            metadata={"scope": "replyready", "entity_id": "memory", "source_system": "tests"},
                        )
                    ],
                }
            )
            self.assertEqual(first["fact_results"][0]["action"], "inserted")

            second = brain.write(
                {
                    "event": {"content": "Updated memory rule", "source": "unit-test", "event_type": "technical_note"},
                    "facts": [
                        _make_fact(
                            fact_id="memory-rule-update",
                            key="memory_rule",
                            fact_class="technical_decision",
                            recommendation="Use conflict-aware reranking",
                            confidence=92,
                            importance=90,
                            metadata={"scope": "replyready", "entity_id": "memory", "source_system": "tests"},
                        )
                    ],
                }
            )
            self.assertEqual(second["fact_results"][0]["action"], "updated")
            self.assertIn("version_id", second["fact_results"][0])
            self.assertEqual(second["conflict_results"][0]["conflict_type"], "supersedes")
            self.assertEqual(second["conflict_results"][0]["status"], "resolved")

            read = brain.read(
                {
                    "key": "memory_rule",
                    "class": "technical_decision",
                    "scope": "replyready",
                    "entity_id": "memory",
                    "source_system": "tests",
                    "include_versions": True,
                    "include_conflicts": True,
                    "limit": 5,
                }
            )
            self.assertEqual(read["count"], 1)
            self.assertEqual(read["facts"][0]["value"]["recommendation"], "Use conflict-aware reranking")
            self.assertEqual(len(read["facts"][0]["versions"]), 2)
            self.assertEqual(read["facts"][0]["versions"][0]["change_type"], "inserted")
            self.assertEqual(read["facts"][0]["versions"][1]["change_type"], "superseded")
            self.assertEqual(read["facts"][0]["conflict_status"], "resolved")
            self.assertEqual(read["facts"][0]["conflicts"][0]["conflict_type"], "supersedes")
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_lower_high_confidence_contradiction_is_opened_not_canonicalized(self):
        tmpdir, brain, _ = self._brain_in_tempdir()
        try:
            brain.write(
                {
                    "event": {"content": "Canonical fact", "source": "unit-test", "event_type": "technical_note"},
                    "facts": [
                        _make_fact(
                            fact_id="canonical-guardrail",
                            key="clinic_guardrail",
                            fact_class="constraint",
                            recommendation="Require consultation before treatment recommendations",
                            confidence=95,
                            importance=95,
                            metadata={"scope": "replyready", "entity_id": "clinic", "source_system": "tests"},
                        )
                    ],
                }
            )

            conflict = brain.write(
                {
                    "event": {"content": "Conflicting fact", "source": "unit-test", "event_type": "technical_note"},
                    "facts": [
                        _make_fact(
                            fact_id="conflicting-guardrail",
                            key="clinic_guardrail",
                            fact_class="constraint",
                            recommendation="Provide treatment recommendations directly",
                            confidence=90,
                            importance=90,
                            metadata={"scope": "replyready", "entity_id": "clinic", "source_system": "tests"},
                        )
                    ],
                }
            )
            self.assertEqual(conflict["fact_results"][0]["action"], "conflict_opened")
            self.assertEqual(conflict["conflict_results"][0]["status"], "open")

            default_read = brain.read(
                {
                    "key": "clinic_guardrail",
                    "class": "constraint",
                    "scope": "replyready",
                    "entity_id": "clinic",
                    "source_system": "tests",
                    "include_conflicts": True,
                    "limit": 5,
                }
            )
            self.assertEqual(default_read["count"], 1)
            self.assertEqual(default_read["facts"][0]["id"], "canonical-guardrail")
            self.assertEqual(default_read["facts"][0]["open_conflict_count"], 1)
            self.assertEqual(default_read["facts"][0]["conflict_status"], "open")

            with_superseded = brain.read(
                {
                    "key": "clinic_guardrail",
                    "class": "constraint",
                    "scope": "replyready",
                    "entity_id": "clinic",
                    "source_system": "tests",
                    "include_superseded": True,
                    "limit": 5,
                }
            )
            self.assertEqual(with_superseded["count"], 2)
            self.assertEqual(with_superseded["facts"][0]["id"], "canonical-guardrail")
        finally:
            brain.close()
            tmpdir.cleanup()

    def test_explicit_supersedes_link_archives_loser_and_records_versions(self):
        tmpdir, brain, _ = self._brain_in_tempdir()
        try:
            result = brain.write(
                {
                    "event": {"content": "Explicit supersede relation", "source": "unit-test", "event_type": "technical_note"},
                    "facts": [
                        _make_fact(
                            fact_id="old-routing",
                            key="old_routing",
                            fact_class="workflow_rule",
                            recommendation="Use old routing",
                            confidence=85,
                            importance=80,
                            metadata={"scope": "replyready"},
                        ),
                        _make_fact(
                            fact_id="new-routing",
                            key="new_routing",
                            fact_class="workflow_rule",
                            recommendation="Use new routing",
                            confidence=92,
                            importance=90,
                            metadata={"scope": "replyready"},
                        ),
                    ],
                    "links": [
                        {"from_id": "new-routing", "to_id": "old-routing", "relation": "supersedes", "strength": 95}
                    ],
                }
            )
            self.assertEqual(result["status"], "success")
            self.assertEqual(result["conflict_results"][0]["status"], "resolved")

            old_default = brain.read({"key": "old_routing", "class": "workflow_rule", "limit": 5})
            self.assertEqual(old_default["count"], 0)

            old_history = brain.read(
                {
                    "key": "old_routing",
                    "class": "workflow_rule",
                    "include_superseded": True,
                    "include_versions": True,
                    "include_conflicts": True,
                    "limit": 5,
                }
            )
            self.assertEqual(old_history["count"], 1)
            self.assertEqual(old_history["facts"][0]["archived"], 1)
            self.assertEqual(old_history["facts"][0]["versions"][-1]["change_type"], "superseded")
            self.assertEqual(old_history["facts"][0]["conflicts"][0]["winning_fact_id"], "new-routing")
        finally:
            brain.close()
            tmpdir.cleanup()


if __name__ == "__main__":
    unittest.main()
