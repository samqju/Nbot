from datetime import datetime, timezone

import pytest

from nbot.domain import (
    AuthorityStatus, DataStatus, DecisionStatus, DomainError, EvaluationStatus,
    OutcomeStatus, RecordEnvelope, Side, TradeStatus,
)


def test_status_vocabularies_are_explicit():
    assert {item.value for item in DataStatus} == {"COMPLETE", "PARTIAL", "STALE", "GAP", "INVALID", "UNAVAILABLE"}
    assert {item.value for item in DecisionStatus} == {"SELECTED", "REJECTED", "UNSCORABLE"}
    assert {item.value for item in TradeStatus} == {"OPEN", "CLOSED", "UNRESOLVED", "INVALID"}
    assert {item.value for item in OutcomeStatus} == {"IMMATURE", "MATURE", "EXCLUDED"}
    assert {item.value for item in EvaluationStatus} == {"PASS", "FAIL", "WAIT"}
    assert {item.value for item in AuthorityStatus} == {"NONE", "REVIEW_REQUIRED", "APPROVED", "EXPIRED", "REVOKED", "SUSPENDED"}
    assert {item.value for item in Side} == {"LONG", "SHORT"}


def test_record_envelope_normalizes_utc_and_freezes_payload():
    source = {"symbol": "BTCUSDT"}
    record = RecordEnvelope("record-1", "market.snapshot", 1, datetime(2026, 1, 1, tzinfo=timezone.utc), source)
    source["symbol"] = "ETHUSDT"
    assert record.payload["symbol"] == "BTCUSDT"
    assert record.occurred_at.utcoffset().total_seconds() == 0
    with pytest.raises(TypeError):
        record.payload["symbol"] = "XRPUSDT"


@pytest.mark.parametrize("kwargs", [
    {"record_id": "", "record_type": "event", "schema_version": 1, "occurred_at": datetime.now(timezone.utc), "payload": {}},
    {"record_id": "id", "record_type": "", "schema_version": 1, "occurred_at": datetime.now(timezone.utc), "payload": {}},
    {"record_id": "id", "record_type": "event", "schema_version": 0, "occurred_at": datetime.now(timezone.utc), "payload": {}},
])
def test_invalid_record_contracts_are_rejected(kwargs):
    with pytest.raises(DomainError):
        RecordEnvelope(**kwargs)


def test_record_rejects_naive_timestamps():
    with pytest.raises(ValueError):
        RecordEnvelope("id", "event", 1, datetime(2026, 1, 1), {})


def test_record_payload_is_deeply_immutable_and_detached_from_source():
    source = {"nested": {"items": [1, 2]}}
    record = RecordEnvelope("deep", "event", 1, datetime(2026, 1, 1, tzinfo=timezone.utc), source)
    source["nested"]["items"][0] = 99
    assert record.payload["nested"]["items"] == (1, 2)
    with pytest.raises(TypeError):
        record.payload["nested"]["new"] = "value"
