"""Durable persistence tests for rejected-opportunity shadow samples."""
from dataclasses import replace
from pathlib import Path
import sqlite3
import tempfile
import unittest

from test_v5_counterfactual_outcomes import fixtures, persist_sources
from nbot.observation.v5_shadow_sampling import build_rejected_shadow_sample
from nbot.observation.v5_shadow_sample_store import V5ShadowSampleStore


class V5ShadowSampleStoreTests(unittest.TestCase):
    def test_persisted_manifest_is_exact_source_bound_and_idempotent(self):
        decisions, candles, _ = fixtures()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            experience, _ = persist_sources(root, decisions, candles)
            store = V5ShadowSampleStore(root / "v5" / "shadow.db")
            store.initialize()
            manifest = build_rejected_shadow_sample(
                decisions, cycle_id="cycle-1", already_tracked_symbols=(),
            )
            digest = store.append(
                manifest, decision_batch=decisions, experience_path=experience,
            )
            self.assertEqual(digest, store.append(
                manifest, decision_batch=decisions, experience_path=experience,
            ))
            rows = store.rows(digest)
            self.assertEqual(len(rows), len(decisions.records))
            rejected = [row for row in rows if row["decision_status"] == "REJECTED"]
            self.assertEqual(len(rejected), 1)
            self.assertEqual(rejected[0]["disposition"], "SAMPLED")
            self.assertEqual(store.status()["rows"], len(decisions.records))

    def test_rejects_manifest_not_bound_to_persisted_decision_batch(self):
        decisions, candles, _ = fixtures()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            experience, _ = persist_sources(root, decisions, candles)
            store = V5ShadowSampleStore(root / "v5" / "shadow.db")
            store.initialize()
            manifest = build_rejected_shadow_sample(decisions, cycle_id="cycle-1")
            with self.assertRaisesRegex(ValueError, "NOT_PERSISTED"):
                store.append(
                    manifest, decision_batch=decisions,
                    experience_path=root / "missing.db",
                )

    def test_manifest_mutation_is_rejected_before_persistence(self):
        decisions, _, _ = fixtures()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = V5ShadowSampleStore(root / "v5" / "shadow.db")
            store.initialize()
            manifest = build_rejected_shadow_sample(decisions, cycle_id="cycle-1")
            altered = replace(manifest, selected_symbols=())
            with self.assertRaisesRegex(ValueError, "RECOMPUTE_MISMATCH"):
                store.append(
                    altered, decision_batch=decisions,
                    experience_path=root / "missing.db",
                )

    def test_store_has_no_order_authority_and_rows_are_immutable(self):
        decisions, candles, _ = fixtures()
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            experience, _ = persist_sources(root, decisions, candles)
            store = V5ShadowSampleStore(root / "v5" / "shadow.db")
            store.initialize()
            manifest = build_rejected_shadow_sample(decisions, cycle_id="cycle-1")
            digest = store.append(
                manifest, decision_batch=decisions, experience_path=experience,
            )
            with sqlite3.connect(store.path) as db:
                with self.assertRaises(sqlite3.IntegrityError):
                    db.execute(
                        "UPDATE v5_shadow_sample_rows SET reason='ALTERED' WHERE batch_digest=?",
                        (digest,),
                    )
            with self.assertRaisesRegex(RuntimeError, "NO_ORDER_AUTHORITY"):
                store.submit_order()


if __name__ == "__main__":
    unittest.main()
