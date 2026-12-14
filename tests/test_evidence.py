from datetime import datetime, timezone
import sqlite3

import pytest

from nbot.config import StorageConfig
from nbot.domain import RecordEnvelope
from nbot.evidence import (
    EvidenceConflictError, EvidenceSafeHoldError, EvidenceStore, EvidenceError,
    archive_evidence_database, restore_evidence_archive, verify_evidence_archive,
    read_verified_evidence_records, _hash_record,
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



def test_incremental_archive_verifies_and_restores_exact_hash_chain(tmp_path):
    database = tmp_path / "live.sqlite3"
    archive = tmp_path / "archive"
    restored = tmp_path / "restored.sqlite3"
    with make_store(database) as store:
        first = store.append(make_record("archive-1"))
        second = store.append(make_record("archive-2", {"symbol": "ETHUSDT"}))
        ok, message = archive_evidence_database(database, archive)
        assert ok, message
        assert "added=2" in message
        assert verify_evidence_archive(archive)[0]

        store.append(make_record("archive-3", {"symbol": "SOLUSDT"}))
        ok, message = archive_evidence_database(database, archive)
        assert ok, message
        assert "added=1" in message
        ok, message = archive_evidence_database(database, archive)
        assert ok
        assert "already current" in message

    ok, message = restore_evidence_archive(archive, restored)
    assert ok, message
    with make_store(database) as original, make_store(restored) as recovered:
        original_rows = list(original.iter_records())
        recovered_rows = list(recovered.iter_records())
        assert [row.record_id for row in recovered_rows] == [row.record_id for row in original_rows]
        assert [row.payload for row in recovered_rows] == [row.payload for row in original_rows]
        assert original.verify_integrity().ok
        assert recovered.verify_integrity().ok
        assert first.record_hash != second.record_hash


def test_archive_verifier_detects_segment_tampering(tmp_path):
    database = tmp_path / "live.sqlite3"
    archive = tmp_path / "archive"
    with make_store(database) as store:
        store.append(make_record("archive-tamper"))
    ok, message = archive_evidence_database(database, archive)
    assert ok, message
    segment = next(archive.glob("segment-*.jsonl.gz"))
    segment.write_bytes(segment.read_bytes() + b"tamper")
    ok, message = verify_evidence_archive(archive)
    assert not ok
    assert "checksum mismatch" in message


def test_archive_extension_refuses_live_database_that_diverged_from_anchor(tmp_path):
    database = tmp_path / "live.sqlite3"
    archive = tmp_path / "archive"
    with make_store(database) as store:
        store.append(make_record("archive-anchor"))
    assert archive_evidence_database(database, archive)[0]

    connection = sqlite3.connect(database)
    connection.execute("DROP TRIGGER evidence_records_no_update")
    connection.execute("UPDATE evidence_records SET payload_json='{}'")
    connection.commit()
    connection.close()

    ok, message = archive_evidence_database(database, archive)
    assert not ok
    assert "predecessor mismatch" in message or "hash mismatch" in message


def test_archive_restore_refuses_existing_destination(tmp_path):
    database = tmp_path / "live.sqlite3"
    archive = tmp_path / "archive"
    with make_store(database) as store:
        store.append(make_record("archive-existing"))
    assert archive_evidence_database(database, archive)[0]
    existing = tmp_path / "existing.sqlite3"
    existing.write_text("do not overwrite")
    ok, message = restore_evidence_archive(archive, existing)
    assert not ok
    assert "refusing to overwrite" in message



def test_archive_backed_replay_reconciles_prefix_and_reads_live_suffix(tmp_path):
    database = tmp_path / "replay.sqlite3"
    archive = tmp_path / "replay-archive"
    with EvidenceStore(StorageConfig(sqlite_path=str(database))) as store:
        first = store.append(make_record("replay-1"))
        second = store.append(make_record("replay-2", {"symbol": "ETHUSDT"}))
        ok, message = archive_evidence_database(database, archive)
        assert ok, message
        third = store.append(make_record("replay-3", {"symbol": "SOLUSDT"}))
        replayed = tuple(store.iter_records_with_archive(archive))
        assert [item.record_id for item in replayed] == ["replay-1", "replay-2", "replay-3"]
        assert [item.record_id for item in store.iter_records()] == [item.record_id for item in replayed]
        assert replayed[-1].record_id == third.record_id
        assert replayed[0].record_id == first.record_id
        assert replayed[1].record_id == second.record_id


def test_archive_backed_replay_refuses_live_prefix_divergence(tmp_path):
    database = tmp_path / "replay-diverged.sqlite3"
    archive = tmp_path / "replay-diverged-archive"
    with EvidenceStore(StorageConfig(sqlite_path=str(database))) as store:
        store.append(make_record("replay-anchor"))
        ok, message = archive_evidence_database(database, archive)
        assert ok, message
        store._connection.execute("DROP TRIGGER evidence_records_no_update")
        store._connection.execute(
            "UPDATE evidence_records SET payload_json='{}' WHERE sequence=1"
        )
        try:
            tuple(store.iter_records_with_archive(archive))
        except Exception as exc:
            assert "divergence" in str(exc) or "hash-chain" in str(exc)
        else:
            raise AssertionError("divergent archive/live evidence must be rejected")


def test_append_does_not_rescan_entire_chain_for_each_record(tmp_path, monkeypatch):
    with make_store(tmp_path / "evidence.sqlite3") as store:
        calls = 0
        original = store._check_chain

        def counted_check():
            nonlocal calls
            calls += 1
            return original()

        monkeypatch.setattr(store, "_check_chain", counted_check)
        for index in range(250):
            store.append(make_record(f"bulk-{index}"))
        assert calls == 0
        assert store.verify_integrity().ok
        assert calls == 1


def test_append_detects_tampered_ledger_tail_and_enters_safe_hold(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path) as store:
        store.append(make_record("tail"))
        store._connection.execute("DROP TRIGGER evidence_records_no_update")
        store._connection.execute(
            "UPDATE evidence_records SET payload_json='{}' WHERE record_id='tail'"
        )
        with pytest.raises(EvidenceSafeHoldError):
            store.append(make_record("after-tail-tamper"))
        assert store.safe_hold


def test_append_detects_tampered_existing_duplicate_record(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path) as store:
        store.append(make_record("duplicate"))
        store._connection.execute("DROP TRIGGER evidence_records_no_update")
        store._connection.execute(
            "UPDATE evidence_records SET payload_json='{}' WHERE record_id='duplicate'"
        )
        with pytest.raises(EvidenceSafeHoldError):
            store.append(make_record("duplicate"))
        assert store.safe_hold


def test_append_detects_coherently_rewritten_tail_with_wrong_predecessor(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path) as store:
        store.append(make_record("first"))
        store.append(make_record("tail"))
        store._connection.execute("DROP TRIGGER evidence_records_no_update")
        row = store._connection.execute(
            "SELECT record_id, record_type, schema_version, occurred_at, payload_json, config_digest "
            "FROM evidence_records WHERE record_id='tail'"
        ).fetchone()
        fields = dict(row)
        wrong_previous = "f" * 64
        wrong_hash = _hash_record(wrong_previous, fields)
        store._connection.execute(
            "UPDATE evidence_records SET previous_hash=?, record_hash=? WHERE record_id='tail'",
            (wrong_previous, wrong_hash),
        )
        with pytest.raises(EvidenceSafeHoldError):
            store.append(make_record("after-fork"))
        assert store.safe_hold


def test_append_detects_tampered_immediate_predecessor_hash(tmp_path):
    path = tmp_path / "evidence.sqlite3"
    with make_store(path) as store:
        store.append(make_record("first"))
        store.append(make_record("tail"))
        store._connection.execute("DROP TRIGGER evidence_records_no_update")
        store._connection.execute(
            "UPDATE evidence_records SET record_hash=? WHERE record_id='first'",
            ("e" * 64,),
        )
        with pytest.raises(EvidenceSafeHoldError):
            store.append(make_record("after-predecessor-tamper"))
        assert store.safe_hold



def test_read_verified_evidence_records_uses_read_only_hash_chain_verification(tmp_path):
    path = tmp_path / "readonly.sqlite3"
    with make_store(path) as store:
        store.append(make_record("r1"))
        store.append(make_record("r2", {"symbol": "ETHUSDT"}))

    records = read_verified_evidence_records(path)

    assert [item.record_id for item in records] == ["r1", "r2"]
    assert records[1].payload["symbol"] == "ETHUSDT"


def test_read_verified_evidence_records_rejects_hash_chain_corruption(tmp_path):
    path = tmp_path / "corrupt-readonly.sqlite3"
    with make_store(path) as store:
        store.append(make_record("r1"))
    connection = sqlite3.connect(path)
    connection.execute("DROP TRIGGER evidence_records_no_update")
    connection.execute("UPDATE evidence_records SET payload_json='{}' WHERE record_id='r1'")
    connection.commit()
    connection.close()

    with pytest.raises(EvidenceError, match="record hash mismatch"):
        read_verified_evidence_records(path)


def test_read_verified_evidence_records_refuses_missing_database(tmp_path):
    with pytest.raises(EvidenceError, match="does not exist"):
        read_verified_evidence_records(tmp_path / "missing.sqlite3")
