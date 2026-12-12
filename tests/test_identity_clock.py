from datetime import datetime, timedelta, timezone

import pytest

from nbot.clock import as_utc, utc_now
from nbot.identity import stable_id


def test_stable_id_is_repeatable_and_part_order_matters():
    first = stable_id("market-event", "BTCUSDT", "2026-01-01T00:00:00Z")
    assert first == stable_id("market-event", "BTCUSDT", "2026-01-01T00:00:00Z")
    assert first != stable_id("market-event", "2026-01-01T00:00:00Z", "BTCUSDT")
    assert first != stable_id("decision", "BTCUSDT", "2026-01-01T00:00:00Z")


def test_stable_id_rejects_ambiguous_inputs():
    with pytest.raises(ValueError):
        stable_id("", "x")
    with pytest.raises(ValueError):
        stable_id("namespace")
    with pytest.raises(TypeError):
        stable_id("namespace", 123)


def test_utc_helpers_normalize_offsets_and_reject_naive_values():
    source = datetime(2026, 1, 1, 5, 30, tzinfo=timezone(timedelta(hours=5, minutes=30)))
    normalized = as_utc(source)
    assert normalized.hour == 0 and normalized.minute == 0
    assert normalized.utcoffset() == timedelta(0)
    with pytest.raises(ValueError):
        as_utc(datetime(2026, 1, 1))
    assert utc_now().utcoffset() == timedelta(0)
