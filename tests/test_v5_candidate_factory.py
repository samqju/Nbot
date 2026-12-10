import tempfile
import unittest
from pathlib import Path

from nbot.observation.v5_candidate_factory import (
    Dataset, FEATURE_NAMES, TrainingExample, TrainingPolicy,
    V5CandidateStore, evaluate_candidate, train_candidate,
)


class V5CandidateFactoryTests(unittest.TestCase):
    def _dataset(self, start, events, rows_per_event=4):
        examples = []
        for e in range(events):
            event_ms = start + e * 300_000
            for j in range(rows_per_event):
                features = tuple((e + j + k) / 100.0 for k in range(len(FEATURE_NAMES)))
                examples.append(TrainingExample(
                    f"d-{start}-{e}-{j}", event_ms, event_ms + 5 * 60 * 60 * 1000,
                    f"COIN{j}USDT", "LONG" if j % 2 == 0 else "SHORT",
                    features, ((e + j) % 9 - 4) / 2.0, "a" * 64, True,
                ))
        return Dataset.build(examples)

    def test_train_evaluate_and_immutable_store(self):
        policy = TrainingPolicy(
            min_training_events=20, min_training_rows=80,
            min_evaluation_events=20, min_evaluation_rows=80,
            num_boost_round=30, early_stopping_rounds=5, min_data_in_leaf=5,
        )
        training = self._dataset(0, 25)
        evaluation = self._dataset(7_200_000 + 14_400_000, 22)
        candidate = train_candidate(
            training, model_id="candidate-1", code_revision="abc123", now_ms=99_000_000,
            policy=policy,
        )
        baseline = {row.decision_id: float(row.features[0]) for row in evaluation.examples}
        result = evaluate_candidate(
            candidate, training, evaluation, baseline_id="frozen-baseline-v1",
            baseline_scores=baseline, evaluation_as_of_ms=99_000_000, policy=policy,
        )
        self.assertEqual(result.independent_events, 22)
        self.assertEqual(result.trades, 22)
        self.assertTrue(result.unseen_data)
        self.assertEqual(result.cost_coverage, 1.0)
        with tempfile.TemporaryDirectory() as tmp:
            store = V5CandidateStore(Path(tmp) / "v5" / "candidates.db")
            store.initialize()
            store.register(candidate)
            self.assertEqual(store.get("candidate-1"), candidate)
            self.assertEqual(
                store.record_evaluation(result, now_ms=100_000_000),
                result.evaluation_digest,
            )
            changed = train_candidate(
                training, model_id="candidate-1", code_revision="different-revision",
                now_ms=99_000_001, policy=policy,
            )
            with self.assertRaisesRegex(ValueError, "ID_REUSED"):
                store.register(changed)

    def test_rejects_chronological_overlap_and_same_dataset(self):
        policy = TrainingPolicy(
            min_training_events=10, min_training_rows=20,
            min_evaluation_events=10, min_evaluation_rows=20,
            num_boost_round=20, early_stopping_rounds=5, min_data_in_leaf=3,
        )
        training = self._dataset(0, 12, 2)
        candidate = train_candidate(
            training, model_id="candidate-2", code_revision="abc", now_ms=99_000_000,
            policy=policy,
        )
        with self.assertRaisesRegex(ValueError, "CHRONOLOGY_OR_PURGE"):
            evaluate_candidate(
                candidate, training, self._dataset(1_000_000, 12, 2),
                baseline_id="baseline",
                baseline_scores={row.decision_id: float(row.features[0])
                                  for row in self._dataset(1_000_000, 12, 2).examples},
                evaluation_as_of_ms=99_000_000, policy=policy,
            )


if __name__ == "__main__":
    unittest.main()
