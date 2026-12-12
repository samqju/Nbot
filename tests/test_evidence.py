from datetime import datetime, timezone
import sqlite3

import pytest

from nbot.config import StorageConfig
from nbot.domain import RecordEnvelope
from nbot.evidence import (
    EvidenceConflictError, EvidenceSafeHoldError, EvidenceStore,
)


def make_record(record_id="r1", payload=None):
    return RecordEnvelope(
        record_id=record_id,
        record_type="market.snapshot",
        schema_version=1,
        occurred_at=datetime(2026, 12, 12, tzinfo=timezone.utc),
        payload={"symbol": "BTCUSDT"} if payload is None else payload,
        config_digest="a" * 64,
    )


def make_store(path):
    return EvidenceStore(StorageConfig(sqlite_path=str(path)))


def test_append_and_replay_preserve_order_and_content(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path) as store:
        first = store.append(make_record("r1"))
        second = store.append(make_record("r2", {"symbol": "ETHUSDT"}))
        assert first.inserted and second.inserted
        assert [r.record_id for r in store.iter_records()] == ["r1", "r2"]
        assert list(store.iter_records())[1].payload["symbol"] == "ETHUSDT"
        assert store.verify_integrity().ok


def test_exact_duplicate_append_is_idempotent(tmp_path):
    with make_store(tmp_path / "evidence.sqlite3") as store:
        first = store.append(make_record())
        duplicate = store.append(make_record())
        assert duplicate.inserted is False
        assert duplicate.sequence == first.sequence
        assert duplicate.record_hash == first.record_hash
        assert len(list(store.iter_records())) == 1


def test_conflicting_duplicate_id_is_rejected_without_mutation(tmp_path):
    with make_store(tmp_path / "evidence.sqlite3") as store:
        store.append(make_record())
        with pytest.raises(EvidenceConflictError):
            store.append(make_record(payload={"symbol": "ETHUSDT"}))
        assert len(list(store.iter_records())) == 1
        assert store.verify_integrity().ok


def test_records_cannot_be_updated_or_deleted(tmp_path):
    with make_store(tmp_path / "evidence.sqlite3") as store:
        store.append(make_record())
        with pytest.raises(sqlite3.IntegrityError):
            store._connection.execute("UPDATE evidence_records SET record_type='changed'")
        with pytest.raises(sqlite3.IntegrityError):
            store._connection.execute("DELETE FROM evidence_records")


def test_failed_payload_serialization_does_not_append(tmp_path):
    with make_store(tmp_path / "evidence.sqlite3") as store:
        with pytest.raises(Exception):
            store.append(make_record(payload={"not_json": object()}))
        assert list(store.iter_records()) == []


def test_reopen_replays_and_verifies_existing_records(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path) as store:
        store.append(make_record())
    with make_store(path) as reopened:
        assert reopened.verify_integrity().ok
        assert [r.record_id for r in reopened.iter_records()] == ["r1"]


def test_corruption_places_store_on_safe_hold_after_restart(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path) as store:
        store.append(make_record())
    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER evidence_records_no_update")
    connection.execute("UPDATE evidence_records SET payload_json='{}' WHERE record_id='r1'")
    connection.commit()
    connection.close()

    with make_store(path) as corrupted:
        report = corrupted.verify_integrity()
        assert not report.ok
        assert corrupted.safe_hold
        with pytest.raises(EvidenceSafeHoldError):
            corrupted.append(make_record("r2"))


def test_store_rejects_unknown_schema_version(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path):
        pass
    with pytest.raises(Exception):
        EvidenceStore(StorageConfig(sqlite_path=str(path), schema_version=2))


def test_default_storage_directory_is_created(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    with EvidenceStore(StorageConfig()) as store:
        result = store.append(make_record())
        assert result.inserted
    assert (tmp_path / "data" / "nbot.sqlite3").exists()
