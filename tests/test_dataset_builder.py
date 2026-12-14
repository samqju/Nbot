from datetime import datetime, timezone
from decimal import Decimal

from nbot.config import StorageConfig
from nbot.dataset_builder import DatasetBuilder
from nbot.domain import DecisionStatus
from nbot.evidence import EvidenceStore
from nbot.domain import RecordEnvelope

from test_outcomes import NOW_MS, CONFIG_DIGEST, append_sources, decision, make_trade, make_partial_closed_trade


def builder(store):
    return DatasetBuilder(
        store, code_revision="test-revision-1", config_digest=CONFIG_DIGEST,
    )


def test_dataset_builder_persists_rows_and_manifest_deterministically(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "dataset.sqlite3"))) as store:
        make_trade(store)
        first = builder(store).build(NOW_MS + 60000)
        second = builder(store).build(NOW_MS + 60000)
        assert len(first.rows) == 1
        row = first.rows[0]
        assert row.features["price_change_24h_pct"] == Decimal("1")
        assert row.features["quote_volume_usdt"] == Decimal("100000")
        assert "candle_1m_return" not in row.features
        assert first.manifest.dataset_id == second.manifest.dataset_id
        assert first.manifest.content_digest == second.manifest.content_digest
        records = tuple(store.iter_records())
        assert len([item for item in records if item.record_type == "dataset.row"]) == 1
        assert len([item for item in records if item.record_type == "dataset.manifest"]) == 1


def test_dataset_manifest_counts_rejected_decisions_without_labeling_them_losses(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "rejected-population.sqlite3"))) as store:
        item = decision(DecisionStatus.REJECTED)
        append_sources(store, item)
        result = builder(store).build(NOW_MS + 60000)
        assert result.manifest.decision_count == 1
        assert result.manifest.rejected_decision_count == 1
        assert result.manifest.mature_trade_count == 0
        assert result.manifest.excluded_trade_count == 0
        assert result.rows == ()


def test_dataset_builder_excludes_trade_when_decision_snapshot_was_received_late(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "late-feature.sqlite3"))) as store:
        make_trade(store, status="open", snapshot_received_at_ms=NOW_MS + 1)
        result = builder(store).build(NOW_MS + 60000)
        assert result.rows == ()
        assert result.manifest.excluded_trade_count == 1
        assert "MARKET_SNAPSHOT_NOT_POINT_IN_TIME_COMPLETE" in result.manifest.exclusion_reason_counts


def test_dataset_builder_ignores_post_decision_candle_snapshots(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "post-decision-candles.sqlite3"))) as store:
        make_trade(store)
        store.append(RecordEnvelope(
            "late-candles", "market.candles", 1,
            datetime.fromtimestamp((NOW_MS + 5000) / 1000, timezone.utc),
            {"symbol": "BTCUSDT", "as_of_ms": NOW_MS, "interval": "1m", "candles": []},
            CONFIG_DIGEST,
        ))
        result = builder(store).build(NOW_MS + 60000)
        assert len(result.rows) == 1
        assert not any("candle" in key for key in result.rows[0].features)


def test_dataset_builder_rebuild_at_new_cutoff_has_new_manifest_identity(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "cutoff.sqlite3"))) as store:
        make_trade(store)
        first = builder(store).build(NOW_MS + 60000)
        later = builder(store).build(NOW_MS + 61000)
        assert first.manifest.dataset_id != later.manifest.dataset_id



def test_dataset_manifest_counts_unscorable_decisions_without_creating_labels(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "unscorable-population.sqlite3"))) as store:
        item = decision(DecisionStatus.UNSCORABLE)
        append_sources(store, item)
        result = builder(store).build(NOW_MS + 60000)
        assert result.manifest.decision_count == 1
        assert result.manifest.unscorable_decision_count == 1
        assert result.manifest.mature_trade_count == 0
        assert result.rows == ()



def test_dataset_builder_can_replay_verified_archive_and_live_suffix(tmp_path):
    database = tmp_path / "archive-dataset.sqlite3"
    archive = tmp_path / "archive-dataset"
    with EvidenceStore(StorageConfig(sqlite_path=str(database))) as store:
        make_trade(store)
        ok, message = __import__(
            "nbot.evidence", fromlist=["archive_evidence_database"]
        ).archive_evidence_database(database, archive)
        assert ok, message

        archived_result = DatasetBuilder(
            store,
            code_revision="test-revision-1",
            config_digest=CONFIG_DIGEST,
            archive_dir=str(archive),
        ).build(NOW_MS + 60000)
        assert len(archived_result.rows) == 1
        assert archived_result.manifest.mature_trade_count == 1

        # Outcome and dataset records are appended after the archive snapshot.
        # A subsequent archive-backed build must combine the verified archived
        # prefix with this live suffix without duplicating any record.
        second = DatasetBuilder(
            store,
            code_revision="test-revision-1",
            config_digest=CONFIG_DIGEST,
            archive_dir=str(archive),
        ).build(NOW_MS + 60000)
        assert second.manifest.dataset_id == archived_result.manifest.dataset_id
        assert second.manifest.source_population_digest == archived_result.manifest.source_population_digest



def test_dataset_builder_includes_partial_close_pnl_in_mature_label(tmp_path):
    with EvidenceStore(StorageConfig(sqlite_path=str(tmp_path / "partial-dataset.sqlite3"))) as store:
        opened, partial_record, closed = make_partial_closed_trade(store)
        result = builder(store).build(NOW_MS + 120000)
        assert len(result.rows) == 1, result.outcomes[0].reason_codes
        row = result.rows[0]
        expected_pnl = (
            Decimal(partial_record.payload["event_details"]["realized_net_pnl"])
            + closed.net_pnl
        )
        assert row.outcome.net_pnl_usdt == expected_pnl
        assert row.outcome.entry_gross_notional == opened.gross_notional
        assert row.outcome.planned_stop_risk == opened.planned_stop_risk
        assert result.manifest.actual_trade_count == 1
        assert result.manifest.mature_trade_count == 1
