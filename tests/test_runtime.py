from __future__ import annotations

from datetime import datetime, timezone
import json
from pathlib import Path

from nbot.config import StorageConfig
from nbot.domain import RecordEnvelope
from nbot.evidence import EvidenceStore
from nbot.runtime import CycleAcceptanceTracker, HealthReporter, HEALTH_STAGE_MAX_SECONDS, _ContinuousStreamSupervisor, backup_database, check_health, disk_usage_percent, load_config, network_preflight, preflight, restore_database, verify_database, write_health, _wait_without_stream, seconds_until_next_boundary


def test_load_toml_config_converts_interval_arrays(tmp_path: Path):
    config_path = tmp_path / "config.toml"
    config_path.write_text(
        '[market]\ncandle_intervals = ["1m", "1h"]\n'
        'full_structure_intervals = ["1h"]\n'
        'deep_structure_intervals = []\n'
        '[storage]\nsqlite_path = "state.sqlite3"\n',
        encoding="utf-8",
    )
    config = load_config(config_path)
    assert config.market.candle_intervals == ("1m", "1h")
    assert config.market.full_structure_intervals == ("1h",)
    assert config.market.deep_structure_intervals == ()
    assert config.storage.sqlite_path == "state.sqlite3"


def test_health_file_atomic_write_and_staleness(tmp_path: Path):
    health_path = tmp_path / "health.json"
    write_health(health_path, {
        "status": "ok",
        "updated_at": datetime.now(timezone.utc).isoformat(),
        "cycle_number": 1,
    })
    ok, message = check_health(health_path)
    assert ok
    assert "healthy" in message
    payload = json.loads(health_path.read_text(encoding="utf-8"))
    assert payload["cycle_number"] == 1


def test_database_verify_and_online_backup(tmp_path: Path):
    source = tmp_path / "source.sqlite3"
    backup = tmp_path / "backup" / "copy.sqlite3"
    store = EvidenceStore(StorageConfig(sqlite_path=str(source)))
    store.append(RecordEnvelope(
        record_id="backup-test-record",
        record_type="market.snapshot",
        schema_version=1,
        occurred_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        payload={"symbol": "BTCUSDT"},
        config_digest="a" * 64,
    ))
    store.close()
    ok, message = verify_database(source)
    assert ok
    assert "1 evidence records" in message
    backup_database(source, backup)
    ok, message = verify_database(backup)
    assert ok
    assert "integrity ok" in message


def test_preflight_validates_config_and_evidence_without_market_access(tmp_path: Path):
    config_path = tmp_path / "config.toml"
    database_path = tmp_path / "state.sqlite3"
    config_path.write_text(
        f'[storage]\nsqlite_path = "{database_path}"\n',
        encoding="utf-8",
    )
    ok, message = preflight(config_path)
    assert ok
    assert "preflight ok" in message
    assert "evidence records=0" in message
    assert database_path.exists()


def test_invalid_health_file_fails_closed(tmp_path: Path):
    ok, message = check_health(tmp_path / "missing.json")
    assert not ok
    assert "unavailable" in message



def test_empty_scan_wait_is_bounded_and_checks_shutdown(monkeypatch):
    import nbot.runtime as runtime

    clock = {"now": 0.0}
    sleeps = []

    def monotonic():
        return clock["now"]

    def sleep(seconds):
        sleeps.append(seconds)
        clock["now"] += seconds

    monkeypatch.setattr(runtime.time, "monotonic", monotonic)
    monkeypatch.setattr(runtime.time, "sleep", sleep)
    _wait_without_stream(1, lambda: False)
    assert sum(sleeps) == 1
    assert all(0 < item <= 0.25 for item in sleeps)

    calls = {"count": 0}

    def stop_after_one_sleep(seconds):
        calls["count"] += 1

    monkeypatch.setattr(runtime.time, "sleep", stop_after_one_sleep)
    _wait_without_stream(60, lambda: calls["count"] > 0)
    assert calls["count"] == 1



def test_health_reporter_refreshes_during_long_running_stage(tmp_path: Path):
    import time

    health_path = tmp_path / "health.json"
    reporter = HealthReporter(health_path, interval_seconds=1)
    try:
        reporter.set_stage("observation")
        first = json.loads(health_path.read_text(encoding="utf-8"))["updated_at"]
        time.sleep(1.2)
        second_payload = json.loads(health_path.read_text(encoding="utf-8"))
        assert second_payload["updated_at"] > first
        assert second_payload["stage"] == "observation"
        assert second_payload["status"] == "ok"
        ok, message = check_health(health_path)
        assert ok
        assert "stage=observation" in message
    finally:
        reporter.close()


def test_health_check_rejects_a_stuck_runtime_stage(tmp_path: Path):
    health_path = tmp_path / "health.json"
    old_stage = datetime.fromtimestamp(
        datetime.now(timezone.utc).timestamp() - HEALTH_STAGE_MAX_SECONDS - 10,
        timezone.utc,
    ).isoformat()
    write_health(health_path, {
        "status": "ok",
        "stage": "observation",
        "stage_started_at": old_stage,
        "updated_at": datetime.now(timezone.utc).isoformat(),
    })
    ok, message = check_health(health_path)
    assert not ok
    assert "appears stalled" in message

def test_observation_schedule_uses_exchange_aligned_ten_minute_boundaries():
    # 12:03:00 exchange time -> 12:10:00, less time already spent scanning.
    exchange_time_ms = 12 * 60 * 60 * 1000 + 3 * 60 * 1000
    assert seconds_until_next_boundary(exchange_time_ms, 600, 120.0) == 300.0
    assert seconds_until_next_boundary(exchange_time_ms, 600, 420.0) == 0.0


def test_observation_schedule_rejects_invalid_intervals_and_exchange_times():
    import pytest

    with pytest.raises(ValueError):
        seconds_until_next_boundary(-1, 600)
    with pytest.raises(ValueError):
        seconds_until_next_boundary(1, 60)
    with pytest.raises(ValueError):
        seconds_until_next_boundary(1, 600, -1)



def test_backup_rejects_valid_sqlite_with_broken_evidence_chain(tmp_path: Path):
    import sqlite3
    import pytest

    source = tmp_path / "corrupt-source.sqlite3"
    backup = tmp_path / "backup" / "corrupt-copy.sqlite3"
    store = EvidenceStore(StorageConfig(sqlite_path=str(source)))
    store.append(RecordEnvelope(
        record_id="tamper-test-record",
        record_type="market.snapshot",
        schema_version=1,
        occurred_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
        payload={"symbol": "BTCUSDT"},
        config_digest="a" * 64,
    ))
    store.close()

    connection = sqlite3.connect(source)
    connection.execute("DROP TRIGGER evidence_records_no_update")
    connection.execute("UPDATE evidence_records SET payload_json='{}'")
    connection.commit()
    connection.close()

    with pytest.raises(RuntimeError, match="evidence-chain verification failed"):
        backup_database(source, backup)



def test_disk_usage_monitor_reports_existing_filesystem(tmp_path):
    percent = disk_usage_percent(tmp_path / "not-created-yet" / "nbot.sqlite3")
    assert 0 <= percent <= 100


def test_network_preflight_checks_public_snapshot_without_creating_evidence(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import nbot.runtime as runtime

    config_path = tmp_path / "config.toml"
    database_path = tmp_path / "state.sqlite3"
    config_path.write_text(
        f'[storage]\nsqlite_path = "{database_path}"\n',
        encoding="utf-8",
    )

    class FakeAdapter:
        def __init__(self, _config):
            pass

        def capture_snapshot(self):
            return SimpleNamespace(exchange_time_ms=123456789, eligible_symbols=("BTCUSDT", "ETHUSDT"))

    monkeypatch.setattr(runtime, "BinancePublicMarketAdapter", FakeAdapter)
    ok, message = network_preflight(config_path)
    assert ok
    assert "eligible_symbols=2" in message
    assert not database_path.exists()


def test_network_preflight_rejects_untrustworthy_public_snapshot(tmp_path, monkeypatch):
    from types import SimpleNamespace
    import nbot.runtime as runtime

    config_path = tmp_path / "config.toml"
    config_path.write_text("[market]\nexchange = 'binance'\n", encoding="utf-8")

    class FakeAdapter:
        def __init__(self, _config):
            pass

        def capture_snapshot(self):
            return SimpleNamespace(exchange_time_ms=None, eligible_symbols=("BTCUSDT",))

    monkeypatch.setattr(runtime, "BinancePublicMarketAdapter", FakeAdapter)
    ok, message = network_preflight(config_path)
    assert not ok
    assert "no trustworthy exchange time" in message



def test_continuous_stream_supervisor_keeps_stream_separate_and_restarts_on_position_change(monkeypatch):
    import asyncio
    import threading
    import time
    from types import SimpleNamespace
    import nbot.runtime as runtime

    started = threading.Event()
    runs = []
    closed_stores = []

    class FakeStore:
        safe_hold = False

        def close(self):
            closed_stores.append(True)

    class FakeApp:
        def __init__(self, _config, _store):
            self.engine = SimpleNamespace(
                open_trades=(SimpleNamespace(symbol="BTCUSDT"),),
                safe_hold=False,
            )

        def paper_engine(self, _policy):
            return self.engine

        async def run_market_stream(self, _cycle, stop_event, on_quote=None):
            runs.append(threading.get_ident())
            started.set()
            while not stop_event.is_set():
                await asyncio.sleep(0.01)

    monkeypatch.setattr(runtime, "EvidenceStore", lambda _config: FakeStore())
    monkeypatch.setattr(runtime, "V6Application", FakeApp)
    supervisor = _ContinuousStreamSupervisor(SimpleNamespace(storage=object()), object())
    supervisor.start()
    try:
        supervisor.update_cycle(object())
        assert started.wait(2)
        first_count = len(runs)
        supervisor.update_cycle(object(), refresh_subscriptions=True)
        deadline = time.monotonic() + 4
        while len(runs) <= first_count and time.monotonic() < deadline:
            time.sleep(0.02)
        assert len(runs) > first_count
        assert len(set(runs)) == 1
    finally:
        supervisor.close()
    assert closed_stores



def test_verified_backup_can_be_restored_to_new_path_without_overwrite(tmp_path):
    source = tmp_path / "source.sqlite3"
    backup = tmp_path / "backup.sqlite3"
    restored = tmp_path / "restored.sqlite3"
    store = EvidenceStore(StorageConfig(sqlite_path=str(source)))
    store.append(RecordEnvelope(
        record_id="restore-record-1",
        record_type="test.restore",
        schema_version=1,
        occurred_at=datetime.now(timezone.utc),
        payload={"value": "preserve"},
        config_digest="restore-test",
    ))
    store.close()
    backup_database(source, backup)
    ok, message = restore_database(backup, restored)
    assert ok
    assert "records=1" in message
    assert verify_database(restored)[0]
    ok, message = restore_database(backup, restored)
    assert not ok
    assert "refusing to overwrite" in message


def test_storage_checkpoint_verifies_and_preserves_append_only_evidence(tmp_path):
    from nbot.runtime import checkpoint_database

    database = tmp_path / "checkpoint.sqlite3"
    store = EvidenceStore(StorageConfig(sqlite_path=str(database)))
    try:
        store.append(RecordEnvelope(
            record_id="checkpoint-preserve-1",
            record_type="test.checkpoint",
            schema_version=1,
            occurred_at=datetime.now(timezone.utc),
            payload={"must_survive": True},
            config_digest="checkpoint-test",
        ))
        ok, message = checkpoint_database(database)
        assert ok, message
        assert "No evidence records were deleted" in message
        assert [record.record_id for record in store.iter_records()] == ["checkpoint-preserve-1"]
        assert store.verify_integrity().ok
    finally:
        store.close()


def test_storage_checkpoint_refuses_a_broken_evidence_chain(tmp_path):
    import sqlite3
    from nbot.runtime import checkpoint_database

    database = tmp_path / "checkpoint-corrupt.sqlite3"
    store = EvidenceStore(StorageConfig(sqlite_path=str(database)))
    store.append(RecordEnvelope(
        record_id="checkpoint-corrupt-1",
        record_type="test.checkpoint",
        schema_version=1,
        occurred_at=datetime.now(timezone.utc),
        payload={"original": True},
        config_digest="checkpoint-test",
    ))
    store.close()
    connection = sqlite3.connect(database)
    connection.execute("DROP TRIGGER evidence_records_no_update")
    connection.execute("UPDATE evidence_records SET payload_json='{}'")
    connection.commit()
    connection.close()

    ok, message = checkpoint_database(database)
    assert not ok
    assert "refused" in message



def test_cycle_acceptance_tracker_measures_scan_latency_and_requires_twenty_successes():
    tracker = CycleAcceptanceTracker()
    for index in range(19):
        snapshot = tracker.record_success(179.0 if index < 18 else 181.0)
    assert snapshot["consecutive_successful_cycles"] == 19
    assert snapshot["recent_scan_window_count"] == 19
    assert snapshot["scan_latency_gate_passed"] is False
    assert snapshot["twenty_cycle_gate_passed"] is False

    snapshot = tracker.record_success(120.0)
    assert snapshot["consecutive_successful_cycles"] == 20
    assert snapshot["recent_scan_window_count"] == 20
    assert snapshot["recent_scans_within_3m"] == 19
    assert snapshot["recent_scans_within_3m_fraction"] == 0.95
    assert snapshot["scan_latency_gate_passed"] is True
    assert snapshot["twenty_cycle_gate_passed"] is True

    snapshot = tracker.record_failure()
    assert snapshot["consecutive_successful_cycles"] == 0
    assert snapshot["twenty_cycle_gate_passed"] is False


def test_cycle_acceptance_tracker_rejects_invalid_scan_durations():
    import pytest

    tracker = CycleAcceptanceTracker()
    for invalid in (-1, float("nan"), float("inf"), True, "3"):
        with pytest.raises(ValueError):
            tracker.record_success(invalid)


def test_rest_position_quote_poll_delivers_fresh_quotes_for_every_open_symbol():
    import asyncio
    from types import SimpleNamespace
    from nbot.runtime import _poll_position_quotes

    quotes = {
        "BTCUSDT": SimpleNamespace(symbol="BTCUSDT", time_ms=1000),
        "ETHUSDT": SimpleNamespace(symbol="ETHUSDT", time_ms=1001),
    }
    calls = []
    class FakeAdapter:
        def fetch_book_quotes(self, symbols):
            calls.append(symbols)
            return {symbol: quotes[symbol] for symbol in symbols}

        def current_time_ms(self):
            return 2000

    delivered = []
    count = asyncio.run(_poll_position_quotes(
        SimpleNamespace(market_adapter=FakeAdapter()),
        ("BTCUSDT", "ETHUSDT"),
        lambda quote, timestamp: delivered.append((quote.symbol, timestamp)),
    ))
    assert count == 2
    assert calls == [("BTCUSDT", "ETHUSDT")]
    assert delivered == [("BTCUSDT", 2000), ("ETHUSDT", 2000)]


def _position_supervisor_test_app():
    from decimal import Decimal
    from types import SimpleNamespace

    def trade(symbol, side, stop):
        return SimpleNamespace(
            trade_id=f"trade-{symbol}", symbol=symbol,
            side=SimpleNamespace(value=side), status=SimpleNamespace(value="OPEN"),
            stop_price=Decimal(stop), entry_time_ms=100,
        )

    class Book:
        def __init__(self):
            self.open_trades = [trade("BTCUSDT", "LONG", "100"), trade("ETHUSDT", "SHORT", "110")]
            self.safe_hold = False
            self.equity = Decimal("10000")

        def enter_safe_hold(self):
            self.safe_hold = True

    class App:
        def __init__(self):
            self.book = Book()
            self.closed = []

        def paper_engine(self, _policy):
            return self.book

        def fetch_funding_evidence(self, symbol, start, end):
            return (symbol, start, end)

        def close_paper_trade(self, trade_id, quote, timestamp, funding, reason, policy):
            self.closed.append((trade_id, quote.symbol, timestamp, reason))
            self.book.open_trades = [
                item for item in self.book.open_trades if item.trade_id != trade_id
            ]
            return SimpleNamespace(status=SimpleNamespace(value="CLOSED"))

    return App()


def test_position_supervisor_restarts_stream_when_wss_stop_closes_a_position(monkeypatch):
    import asyncio
    from decimal import Decimal
    import nbot.runtime as runtime

    app = _position_supervisor_test_app()
    runs = []

    async def no_rest_poll(_app, _symbols, _on_quote):
        await asyncio.sleep(0)
        return 0

    async def stream(_cycle, stop_event, on_quote=None):
        runs.append(True)
        quote = type("Quote", (), {
            "symbol": "BTCUSDT", "bid_price": Decimal("99"),
            "ask_price": Decimal("99.1"), "time_ms": 200,
        })()
        on_quote(quote, 200)
        while not stop_event.is_set():
            await asyncio.sleep(0.01)

    app.run_market_stream = stream
    monkeypatch.setattr(runtime, "_poll_position_quotes", no_rest_poll)
    supervisor = runtime._ContinuousStreamSupervisor(
        type("Config", (), {})(), object()
    )
    supervisor._run_stream(app, object())

    assert len(runs) == 1
    assert [item[0] for item in app.closed] == ["trade-BTCUSDT"]
    assert [item.symbol for item in app.book.open_trades] == ["ETHUSDT"]
    assert not app.book.safe_hold


def test_position_supervisor_uses_same_close_path_for_rest_fallback(monkeypatch):
    import asyncio
    from decimal import Decimal
    import nbot.runtime as runtime

    app = _position_supervisor_test_app()

    async def stream(_cycle, stop_event, on_quote=None):
        while not stop_event.is_set():
            await asyncio.sleep(0.01)

    async def rest_poll(_app, _symbols, on_quote):
        quote = type("Quote", (), {
            "symbol": "BTCUSDT", "bid_price": Decimal("99"),
            "ask_price": Decimal("99.1"), "time_ms": 201,
        })()
        on_quote(quote, 201)
        return 1

    app.run_market_stream = stream
    monkeypatch.setattr(runtime, "_poll_position_quotes", rest_poll)
    supervisor = runtime._ContinuousStreamSupervisor(
        type("Config", (), {})(), object()
    )
    supervisor._run_stream(app, object())

    assert [item[0] for item in app.closed] == ["trade-BTCUSDT"]
    assert [item.symbol for item in app.book.open_trades] == ["ETHUSDT"]
    assert not app.book.safe_hold


def test_position_supervisor_retains_open_positions_during_rest_outage(monkeypatch):
    import asyncio
    import threading
    import time
    import nbot.runtime as runtime

    app = _position_supervisor_test_app()
    stream_started = threading.Event()

    async def stream(_cycle, stop_event, on_quote=None):
        stream_started.set()
        while not stop_event.is_set():
            await asyncio.sleep(0.01)

    async def failed_rest_poll(_app, _symbols, _on_quote):
        raise TimeoutError("simulated REST outage")

    app.run_market_stream = stream
    monkeypatch.setattr(runtime, "_poll_position_quotes", failed_rest_poll)
    supervisor = runtime._ContinuousStreamSupervisor(
        type("Config", (), {})(), object()
    )
    worker = threading.Thread(target=supervisor._run_stream, args=(app, object()))
    worker.start()
    assert stream_started.wait(2)
    time.sleep(0.1)
    supervisor._stop.set()
    worker.join(3)

    assert not worker.is_alive()
    assert app.closed == []
    assert {item.symbol for item in app.book.open_trades} == {"BTCUSDT", "ETHUSDT"}
    assert not app.book.safe_hold


def test_position_supervisor_recovers_open_positions_before_first_scan(monkeypatch):
    import asyncio
    import threading
    from types import SimpleNamespace
    import nbot.runtime as runtime

    stream_started = threading.Event()
    stores = []

    class FakeStore:
        safe_hold = False

        def __init__(self, _config):
            stores.append(self)

        def close(self):
            self.closed = True

    class FakeApp:
        def __init__(self, _config, _store):
            self.book = SimpleNamespace(
                open_trades=(SimpleNamespace(
                    symbol="BTCUSDT", status=SimpleNamespace(value="OPEN")
                ),),
                safe_hold=False,
            )

        def paper_engine(self, _policy):
            return self.book

        async def run_market_stream(self, cycle, stop_event, on_quote=None):
            assert cycle is None
            stream_started.set()
            while not stop_event.is_set():
                await asyncio.sleep(0.01)

    async def no_rest_poll(_app, _symbols, _on_quote):
        await asyncio.sleep(0)
        return 0

    monkeypatch.setattr(runtime, "EvidenceStore", FakeStore)
    monkeypatch.setattr(runtime, "V6Application", FakeApp)
    monkeypatch.setattr(runtime, "_poll_position_quotes", no_rest_poll)
    supervisor = runtime._ContinuousStreamSupervisor(
        SimpleNamespace(storage=object()), object()
    )
    supervisor.start()
    try:
        assert stream_started.wait(2), "recovered positions were not monitored before scan"
    finally:
        supervisor.close()

    assert stores and getattr(stores[0], "closed", False)


def test_position_supervisor_does_not_claim_success_for_unresolved_stop_close(monkeypatch):
    import asyncio
    from decimal import Decimal
    from types import SimpleNamespace
    import nbot.runtime as runtime

    app = _position_supervisor_test_app()

    def unresolved_close(trade_id, quote, timestamp, funding, reason, policy):
        return SimpleNamespace(status=SimpleNamespace(value="UNRESOLVED"))

    app.close_paper_trade = unresolved_close

    async def stream(_cycle, stop_event, on_quote=None):
        quote = type("Quote", (), {
            "symbol": "BTCUSDT", "bid_price": Decimal("99"),
            "ask_price": Decimal("99.1"), "time_ms": 202,
        })()
        on_quote(quote, 202)
        stop_event.set()
        while not stop_event.is_set():
            await asyncio.sleep(0.01)

    async def no_rest_poll(_app, _symbols, _on_quote):
        await asyncio.sleep(0)
        return 0

    app.run_market_stream = stream
    monkeypatch.setattr(runtime, "_poll_position_quotes", no_rest_poll)
    supervisor = runtime._ContinuousStreamSupervisor(
        type("Config", (), {})(), object()
    )
    supervisor._run_stream(app, object())

    assert app.book.safe_hold
    assert {item.symbol for item in app.book.open_trades} == {"BTCUSDT", "ETHUSDT"}


def test_supervisor_restarts_with_exact_surviving_position_symbols_after_close(monkeypatch):
    import asyncio
    import threading
    import time
    from decimal import Decimal
    from types import SimpleNamespace
    import nbot.runtime as runtime

    state = [
        SimpleNamespace(
            trade_id="trade-BTCUSDT", symbol="BTCUSDT",
            side=SimpleNamespace(value="LONG"), status=SimpleNamespace(value="OPEN"),
            stop_price=Decimal("100"), entry_time_ms=100,
        ),
        SimpleNamespace(
            trade_id="trade-ETHUSDT", symbol="ETHUSDT",
            side=SimpleNamespace(value="SHORT"), status=SimpleNamespace(value="OPEN"),
            stop_price=Decimal("110"), entry_time_ms=100,
        ),
    ]
    stream_symbol_sets = []
    second_stream_started = threading.Event()

    class FakeStore:
        safe_hold = False

        def __init__(self, _config):
            pass

        def close(self):
            pass

    class FakeApp:
        def __init__(self, _config, _store):
            self.book = SimpleNamespace(open_trades=state, safe_hold=False, equity=Decimal("10000"))

        def paper_engine(self, _policy):
            return self.book

        def fetch_funding_evidence(self, symbol, start, end):
            return (symbol, start, end)

        def close_paper_trade(self, trade_id, quote, timestamp, funding, reason, policy):
            state[:] = [trade for trade in state if trade.trade_id != trade_id]
            return SimpleNamespace(status=SimpleNamespace(value="CLOSED"))

        async def run_market_stream(self, cycle, stop_event, on_quote=None):
            symbols = tuple(sorted(trade.symbol for trade in self.book.open_trades))
            stream_symbol_sets.append(symbols)
            if len(stream_symbol_sets) == 1:
                quote = SimpleNamespace(
                    symbol="BTCUSDT", bid_price=Decimal("99"),
                    ask_price=Decimal("99.1"), time_ms=200,
                )
                on_quote(quote, 200)
            else:
                second_stream_started.set()
            while not stop_event.is_set():
                await asyncio.sleep(0.01)

    async def no_rest_poll(_app, _symbols, _on_quote):
        await asyncio.sleep(0)
        return 0

    monkeypatch.setattr(runtime, "EvidenceStore", FakeStore)
    monkeypatch.setattr(runtime, "V6Application", FakeApp)
    monkeypatch.setattr(runtime, "_poll_position_quotes", no_rest_poll)
    supervisor = runtime._ContinuousStreamSupervisor(
        SimpleNamespace(storage=object()), object()
    )
    supervisor.start()
    try:
        assert second_stream_started.wait(3), "stream did not restart after position close"
        assert stream_symbol_sets[:2] == [("BTCUSDT", "ETHUSDT"), ("ETHUSDT",)]
    finally:
        supervisor.close()


def test_position_supervisor_recovers_from_rest_outage_and_resumes_closing(monkeypatch):
    import asyncio
    from decimal import Decimal
    import nbot.runtime as runtime

    app = _position_supervisor_test_app()
    calls = []

    async def stream(_cycle, stop_event, on_quote=None):
        while not stop_event.is_set():
            await asyncio.sleep(0.01)

    async def flaky_rest_poll(_app, _symbols, on_quote):
        calls.append(True)
        if len(calls) == 1:
            raise TimeoutError("temporary REST outage")
        quote = SimpleNamespace(
            symbol="BTCUSDT", bid_price=Decimal("99"),
            ask_price=Decimal("99.1"), time_ms=203,
        )
        on_quote(quote, 203)
        return 1

    from types import SimpleNamespace
    app.run_market_stream = stream
    monkeypatch.setattr(runtime, "_poll_position_quotes", flaky_rest_poll)
    monkeypatch.setattr(runtime, "POSITION_REST_POLL_SECONDS", 0.01)
    supervisor = runtime._ContinuousStreamSupervisor(
        type("Config", (), {})(), object()
    )
    supervisor._run_stream(app, object())

    assert len(calls) >= 2
    assert [item[0] for item in app.closed] == ["trade-BTCUSDT"]
    assert [item.symbol for item in app.book.open_trades] == ["ETHUSDT"]
    assert not app.book.safe_hold
