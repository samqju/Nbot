"""Continuous public-data observation and simulated paper-trading runtime."""
from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import signal
import shutil
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from decimal import Decimal

from .app import V6Application
from .config import AppConfig, StorageConfig
from .evidence import EvidenceStore
from .paper import ExitReason, PaperExecutionPolicy, PaperTradeRejected
from .market import BinancePublicMarketAdapter

LOG = logging.getLogger("nbot.runtime")
HEALTH_STAGE_MAX_SECONDS = 1800
SCAN_ACCEPTANCE_LIMIT_SECONDS = 180.0
SCAN_ACCEPTANCE_WINDOW = 20
POSITION_REST_POLL_SECONDS = 5.0


class CycleAcceptanceTracker:
    """Track consecutive successful scans and their bounded latency window."""

    def __init__(self) -> None:
        self.consecutive_successful_cycles = 0
        self.recent_scan_durations_seconds: list[float] = []

    def record_success(self, duration_seconds: float) -> dict[str, object]:
        if isinstance(duration_seconds, bool) or not isinstance(duration_seconds, (int, float)):
            raise ValueError("scan duration must be a finite non-negative number")
        duration = float(duration_seconds)
        if not math.isfinite(duration) or duration < 0:
            raise ValueError("scan duration must be a finite non-negative number")
        self.consecutive_successful_cycles += 1
        self.recent_scan_durations_seconds.append(round(duration, 3))
        self.recent_scan_durations_seconds = self.recent_scan_durations_seconds[-SCAN_ACCEPTANCE_WINDOW:]
        return self.snapshot()

    def record_failure(self) -> dict[str, object]:
        self.consecutive_successful_cycles = 0
        return self.snapshot()

    def snapshot(self) -> dict[str, object]:
        durations = tuple(self.recent_scan_durations_seconds)
        within_limit = sum(value <= SCAN_ACCEPTANCE_LIMIT_SECONDS for value in durations)
        fraction = within_limit / len(durations) if durations else 0.0
        return {
            "consecutive_successful_cycles": self.consecutive_successful_cycles,
            "recent_scan_durations_seconds": list(durations),
            "recent_scan_window_count": len(durations),
            "recent_scans_within_3m": within_limit,
            "recent_scans_within_3m_fraction": round(fraction, 4),
            "scan_latency_gate_passed": (
                len(durations) == SCAN_ACCEPTANCE_WINDOW and fraction >= 0.95
            ),
            "twenty_cycle_gate_passed": self.consecutive_successful_cycles >= SCAN_ACCEPTANCE_WINDOW,
        }


class HealthReporter:
    """Refresh liveness during slow work while exposing long-running stages."""

    def __init__(self, path: str | Path, interval_seconds: int) -> None:
        self.path = path
        self.interval_seconds = interval_seconds
        self._lock = threading.Lock()
        now = datetime.now(timezone.utc).isoformat()
        self._payload: dict[str, object] = {
            "status": "ok",
            "stage": "starting",
            "stage_started_at": now,
            "cycle_number": 0,
        }
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="nbot-health", daemon=True)
        self._write()
        self._thread.start()

    def set_stage(self, stage: str) -> None:
        with self._lock:
            self._payload["status"] = "ok"
            self._payload["stage"] = stage
            self._payload["stage_started_at"] = datetime.now(timezone.utc).isoformat()

    def update(self, values: dict[str, object]) -> None:
        with self._lock:
            self._payload.update(values)
            self._payload["updated_at"] = datetime.now(timezone.utc).isoformat()

    def _write(self) -> None:
        with self._lock:
            payload = dict(self._payload)
            payload["updated_at"] = datetime.now(timezone.utc).isoformat()
        write_health(self.path, payload)

    def _run(self) -> None:
        while not self._stop.wait(self.interval_seconds):
            try:
                self._write()
            except Exception:
                LOG.exception("operational heartbeat refresh failed")

    def close(self) -> None:
        self._stop.set()
        self._thread.join(timeout=max(1, self.interval_seconds + 1))
        self._write()


def load_config(path: str | Path) -> AppConfig:
    """Load strict TOML or JSON configuration; reject unknown/malformed values."""
    source = Path(path).expanduser()
    raw_bytes = source.read_bytes()
    if source.suffix.lower() == ".toml":
        import tomllib
        raw: Any = tomllib.loads(raw_bytes.decode("utf-8"))
    elif source.suffix.lower() == ".json":
        raw = json.loads(raw_bytes.decode("utf-8"))
    else:
        raise ValueError("configuration file must end in .toml or .json")
    if not isinstance(raw, dict):
        raise ValueError("configuration root must be a table/object")
    for group in ("market",):
        values = raw.get(group)
        if isinstance(values, dict):
            for key in ("candle_intervals", "full_structure_intervals", "deep_structure_intervals"):
                if key in values and isinstance(values[key], list):
                    values[key] = tuple(values[key])
    return AppConfig.from_mapping(raw)


def write_health(path: str | Path, payload: dict[str, object]) -> None:
    """Atomically replace a small operational heartbeat document."""
    target = Path(path).expanduser()
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_name(target.name + ".tmp")
    temp.write_text(json.dumps(payload, sort_keys=True) + "\n", encoding="utf-8")
    os.replace(temp, target)


def check_health(path: str | Path, max_age_seconds: int = 180) -> tuple[bool, str]:
    try:
        payload = json.loads(Path(path).expanduser().read_text(encoding="utf-8"))
        timestamp = datetime.fromisoformat(str(payload["updated_at"]))
        age = (datetime.now(timezone.utc) - timestamp.astimezone(timezone.utc)).total_seconds()
        if payload.get("status") != "ok":
            return False, f"service status is {payload.get('status')!r}"
        if age < -30 or age > max_age_seconds:
            return False, f"heartbeat age is {age:.0f}s"
        stage = payload.get("stage")
        stage_started_at = payload.get("stage_started_at")
        if stage and stage_started_at:
            stage_started = datetime.fromisoformat(str(stage_started_at)).astimezone(timezone.utc)
            stage_age = (datetime.now(timezone.utc) - stage_started).total_seconds()
            if stage_age > HEALTH_STAGE_MAX_SECONDS:
                return False, f"service appears stalled in stage {stage!r} for {stage_age:.0f}s"
        return True, f"healthy; heartbeat age {age:.0f}s; stage={stage or 'unknown'}"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return False, f"health record unavailable or invalid: {exc}"


def network_preflight(config_path: str | Path) -> tuple[bool, str]:
    """Verify Binance public futures REST reachability without trading or writing evidence."""
    try:
        config = load_config(config_path)
        adapter = BinancePublicMarketAdapter(config.market)
        snapshot = adapter.capture_snapshot()
        if snapshot.exchange_time_ms is None or not snapshot.eligible_symbols:
            return False, "Binance public-data preflight returned no trustworthy exchange time or eligible symbols"
        return True, (
            "public-data preflight ok; "
            f"exchange_time_ms={snapshot.exchange_time_ms}; "
            f"eligible_symbols={len(snapshot.eligible_symbols)}"
        )
    except Exception as exc:
        return False, f"public-data preflight failed: {exc}"


def preflight(config_path: str | Path) -> tuple[bool, str]:
    """Validate config and evidence-store integrity without making network calls."""
    store: EvidenceStore | None = None
    try:
        config = load_config(config_path)
        store = EvidenceStore(config.storage)
        report = store.verify_integrity()
        if store.safe_hold or not report.ok:
            return False, report.error or "evidence store is on safe hold"
        return True, f"preflight ok; evidence records={report.records_checked}"
    except Exception as exc:
        return False, f"preflight failed: {exc}"
    finally:
        if store is not None:
            store.close()


def disk_usage_percent(path: str | Path) -> float:
    """Return usage percentage for the filesystem holding the evidence database."""
    target = Path(path).expanduser()
    probe = target if target.exists() else target.parent
    while not probe.exists() and probe != probe.parent:
        probe = probe.parent
    usage = shutil.disk_usage(probe)
    if usage.total <= 0:
        raise RuntimeError("filesystem reports an invalid total capacity")
    return (usage.used / usage.total) * 100.0


def checkpoint_database(path: str | Path) -> tuple[bool, str]:
    """Safely truncate SQLite's reclaimable WAL after verifying the immutable ledger.

    This never deletes evidence rows or compacts/re-writes the evidence database.
    A busy checkpoint is reported as deferred so active readers/writers are not
    interrupted; operators can retry during a quieter period.
    """
    database = Path(path).expanduser()
    if not database.is_file():
        return False, f"database does not exist: {database}"
    store = None
    try:
        connection = sqlite3.connect(
            f"file:{database}?mode=rw", uri=True, timeout=5
        )
        try:
            schema_version = int(connection.execute("PRAGMA user_version").fetchone()[0])
        finally:
            connection.close()
        if schema_version < 1:
            return False, "database has no initialized Nbot schema"
        store = EvidenceStore(StorageConfig(
            sqlite_path=str(database),
            schema_version=schema_version,
        ))
        report = store.verify_integrity()
        if store.safe_hold or not report.ok:
            return False, "storage maintenance refused: " + (
                report.error or "evidence store is on safe hold"
            )
        result = store._connection.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()
        busy, log_frames, checkpointed_frames = (int(result[0]), int(result[1]), int(result[2]))
        if busy:
            return False, (
                "WAL checkpoint deferred because SQLite is busy; "
                f"log_frames={log_frames}; checkpointed_frames={checkpointed_frames}"
            )
        return True, (
            "WAL checkpoint completed; "
            f"evidence_records={report.records_checked}; "
            f"log_frames={log_frames}; checkpointed_frames={checkpointed_frames}. "
            "No evidence records were deleted."
        )
    except (sqlite3.Error, OSError, RuntimeError, ValueError) as exc:
        return False, f"storage maintenance failed safely: {exc}"
    finally:
        if store is not None:
            store.close()


def verify_database(path: str | Path) -> tuple[bool, str]:
    db = Path(path).expanduser()
    if not db.exists():
        return False, f"database does not exist: {db}"
    try:
        connection = sqlite3.connect(f"file:{db}?mode=ro", uri=True, timeout=5)
        try:
            result = connection.execute("PRAGMA integrity_check").fetchone()[0]
            count = connection.execute("SELECT COUNT(*) FROM evidence_records").fetchone()[0]
        finally:
            connection.close()
        if result != "ok":
            return False, f"SQLite integrity check failed: {result}"
        return True, f"database integrity ok; {count} evidence records"
    except (sqlite3.Error, OSError) as exc:
        return False, f"database verification failed: {exc}"


def backup_database(source: str | Path, destination: str | Path) -> None:
    """Create and verify a consistent SQLite and evidence-chain backup."""
    src = sqlite3.connect(f"file:{Path(source).expanduser()}?mode=ro", uri=True, timeout=10)
    dst_path = Path(destination).expanduser()
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst = sqlite3.connect(dst_path)
    try:
        schema_version = int(src.execute("PRAGMA user_version").fetchone()[0])
        if schema_version < 1:
            raise RuntimeError("source database has no initialized Nbot schema")
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"backup integrity check failed: {result}")
    finally:
        dst.close()
        src.close()

    # SQLite's page check cannot detect a broken application-level hash chain.
    # Re-open the copied database through the same verifier used at startup.
    verifier = EvidenceStore(StorageConfig(
        sqlite_path=str(dst_path),
        schema_version=schema_version,
    ))
    try:
        report = verifier.verify_integrity()
        if verifier.safe_hold or not report.ok:
            raise RuntimeError(
                "backup evidence-chain verification failed: "
                + (report.error or "evidence store entered safe hold")
            )
    finally:
        verifier.close()


def restore_database(backup_path: str | Path, destination: str | Path) -> tuple[bool, str]:
    """Restore a verified backup to a new path without overwriting existing data."""
    source_path = Path(backup_path).expanduser()
    destination_path = Path(destination).expanduser()
    if not source_path.is_file():
        return False, f"backup does not exist: {source_path}"
    if destination_path.exists():
        return False, f"restore destination already exists; refusing to overwrite: {destination_path}"
    if source_path.resolve() == destination_path.resolve():
        return False, "restore source and destination must be different files"
    temporary_path = destination_path.with_name(destination_path.name + ".restore.tmp")
    source = None
    target = None
    verifier = None
    try:
        source = sqlite3.connect(
            f"file:{source_path}?mode=ro", uri=True, timeout=10
        )
        schema_version = int(source.execute("PRAGMA user_version").fetchone()[0])
        if schema_version < 1:
            raise RuntimeError("backup has no initialized Nbot schema")
        destination_path.parent.mkdir(parents=True, exist_ok=True)
        if temporary_path.exists():
            temporary_path.unlink()
        target = sqlite3.connect(temporary_path)
        source.backup(target)
        result = target.execute("PRAGMA integrity_check").fetchone()[0]
        target.close()
        target = None
        source.close()
        source = None
        if result != "ok":
            raise RuntimeError(f"restored SQLite integrity check failed: {result}")
        verifier = EvidenceStore(StorageConfig(
            sqlite_path=str(temporary_path),
            schema_version=schema_version,
        ))
        report = verifier.verify_integrity()
        if verifier.safe_hold or not report.ok:
            raise RuntimeError(
                "restored evidence-chain verification failed: "
                + (report.error or "evidence store entered safe hold")
            )
        verifier.close()
        verifier = None
        os.replace(temporary_path, destination_path)
        return True, (
            f"restore verified; records={report.records_checked}; "
            f"destination={destination_path}"
        )
    except Exception as exc:
        return False, f"restore failed: {exc}"
    finally:
        if target is not None:
            target.close()
        if source is not None:
            source.close()
        if verifier is not None:
            verifier.close()
        if temporary_path.exists():
            temporary_path.unlink()


def _paper_policy(config: AppConfig) -> PaperExecutionPolicy:
    return PaperExecutionPolicy(
        taker_fee_fraction=config.paper.taker_fee_fraction,
        adverse_slippage_fraction=config.paper.adverse_slippage_fraction,
        quote_freshness_limit_ms=config.paper.quote_freshness_limit_ms,
        version="paper-execution-baseline-v1",
    )


def seconds_until_next_boundary(exchange_time_ms: int, interval_seconds: int, elapsed_seconds: float = 0.0) -> float:
    """Return delay to the next exchange-time-aligned observation boundary."""
    if type(exchange_time_ms) is not int or exchange_time_ms < 0:
        raise ValueError("exchange_time_ms must be a non-negative integer")
    if type(interval_seconds) is not int or interval_seconds < 300 or interval_seconds % 300:
        raise ValueError("interval_seconds must be a multiple of 300 seconds")
    if elapsed_seconds < 0:
        raise ValueError("elapsed_seconds cannot be negative")
    interval_ms = interval_seconds * 1000
    next_boundary_ms = (exchange_time_ms // interval_ms + 1) * interval_ms
    remaining_ms = next_boundary_ms - exchange_time_ms - int(elapsed_seconds * 1000)
    return max(0.0, remaining_ms / 1000)


def _wait_without_stream(duration: int, stopping) -> None:
    """Keep empty-shortlist scans on their configured cadence and remain signal-responsive."""
    deadline = time.monotonic() + duration
    while not stopping():
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            return
        time.sleep(min(0.25, remaining))


def _run_stream_window(app: V6Application, cycle, policy: PaperExecutionPolicy, duration: int, stopping) -> None:
    """Keep WSS live for one scan interval while supervising simulated entries and stops."""
    engine = app.paper_engine(policy)
    def on_quote(quote, received_at_ms: int) -> None:
        if quote is None:
            return
        book = app.paper_engine(policy)
        if book.safe_hold:
            return

        # Existing positions are always supervised before any new entry is considered.
        for trade in tuple(book.open_trades):
            if trade.status.value != "OPEN" or trade.symbol != quote.symbol:
                continue
            triggered = (
                quote.bid_price <= trade.stop_price
                if trade.side.value == "LONG"
                else quote.ask_price >= trade.stop_price
            )
            if not triggered:
                continue
            try:
                funding = app.fetch_funding_evidence(
                    trade.symbol, trade.entry_time_ms, received_at_ms
                )
                app.close_paper_trade(
                    trade.trade_id, quote, received_at_ms, funding,
                    ExitReason.STOP, policy,
                )
                LOG.warning(
                    "paper stop executed symbol=%s trade_id=%s equity=%s",
                    trade.symbol, trade.trade_id, book.equity,
                )
            except Exception:
                book.enter_safe_hold()
                LOG.exception(
                    "paper stop could not be reconciled; account placed on safe hold trade_id=%s",
                    trade.trade_id,
                )
                return


    async def supervise() -> None:
        stop_event = asyncio.Event()
        stream_task = asyncio.create_task(
            app.run_market_stream(cycle, stop_event, on_quote=on_quote)
        )
        deadline = asyncio.get_running_loop().time() + duration
        try:
            while not stopping() and asyncio.get_running_loop().time() < deadline:
                if stream_task.done():
                    await stream_task
                    raise RuntimeError("market stream supervisor stopped unexpectedly")
                await asyncio.sleep(0.25)
        finally:
            stop_event.set()
            try:
                await stream_task
            except Exception:
                if not stopping():
                    raise

    asyncio.run(supervise())


async def _poll_position_quotes(app: V6Application, symbols: tuple[str, ...], on_quote) -> int:
    """Fetch one bounded REST quote snapshot without blocking the WSS event loop."""
    quotes = await asyncio.to_thread(app.market_adapter.fetch_book_quotes, symbols)
    # Compare the exchange-time quote timestamp with local receive time so a
    # slow REST response cannot make an old snapshot appear instantaneously fresh.
    received_at_ms = app.market_adapter.current_time_ms()
    market_stream = getattr(app, "market_stream", None)
    if market_stream is not None and not market_stream.reconcile_quotes(
        quotes, received_at_ms, snapshot_id="position-rest-verification",
    ):
        raise RuntimeError("REST position quote verification returned an invalid or stale quote")
    for symbol in symbols:
        on_quote(quotes[symbol], received_at_ms)
    return len(quotes)


class _ContinuousStreamSupervisor:
    """Own a separate SQLite connection and keep position WSS active across scans."""

    def __init__(self, config: AppConfig, policy: PaperExecutionPolicy) -> None:
        self.config = config
        self.policy = policy
        self._stop = threading.Event()
        self._refresh = threading.Event()
        self._lock = threading.Lock()
        self._cycle = None
        self._thread = threading.Thread(
            target=self._run, name="nbot-position-stream", daemon=True
        )

    def start(self) -> None:
        self._thread.start()

    def update_cycle(self, cycle, *, refresh_subscriptions: bool = False) -> None:
        with self._lock:
            self._cycle = cycle
        if refresh_subscriptions:
            self._refresh.set()

    def _run_stream(self, app: V6Application, cycle) -> None:
        """Manage every recovered open position until its subscription set changes.

        WSS is the primary quote source. A bounded bulk REST poll is an independent
        fallback. Both sources use the same serialized quote-to-position transition
        path, so one quote cannot race itself into duplicate close accounting.
        """
        subscribed = {
            trade.symbol for trade in app.paper_engine(self.policy).open_trades
        }
        if not subscribed:
            return

        async def supervise() -> None:
            stop_event = asyncio.Event()

            def on_quote(quote, received_at_ms: int) -> None:
                if quote is None:
                    return
                book = app.paper_engine(self.policy)
                if book.safe_hold:
                    return
                for trade in tuple(book.open_trades):
                    if trade.status.value != "OPEN" or trade.symbol != quote.symbol:
                        continue
                    triggered = (
                        quote.bid_price <= trade.stop_price
                        if trade.side.value == "LONG"
                        else quote.ask_price >= trade.stop_price
                    )
                    if not triggered:
                        continue
                    try:
                        funding = app.fetch_funding_evidence(
                            trade.symbol, trade.entry_time_ms, received_at_ms
                        )
                        closed = app.close_paper_trade(
                            trade.trade_id, quote, received_at_ms, funding,
                            ExitReason.STOP, self.policy,
                        )
                        if closed.status.value != "CLOSED":
                            book.enter_safe_hold()
                            LOG.error(
                                "paper stop triggered but close is unresolved; "
                                "position retained and account placed on safe hold "
                                "symbol=%s trade_id=%s status=%s",
                                trade.symbol, trade.trade_id, closed.status.value,
                            )
                            return
                        LOG.warning(
                            "paper stop executed symbol=%s trade_id=%s equity=%s "
                            "quote_time_ms=%s",
                            trade.symbol, trade.trade_id, book.equity, quote.time_ms,
                        )
                    except Exception:
                        book.enter_safe_hold()
                        LOG.exception(
                            "paper stop could not be reconciled; account placed on safe hold "
                            "trade_id=%s",
                            trade.trade_id,
                        )
                        return

                # A close changes the exact WSS subscription set. Stop this
                # stream cleanly; the outer worker reloads the durable book and
                # starts a fresh stream for the surviving positions.
                remaining = {
                    trade.symbol for trade in book.open_trades
                }
                if remaining != subscribed:
                    LOG.info(
                        "paper position set changed; refreshing stream subscriptions "
                        "previous=%s current=%s",
                        ",".join(sorted(subscribed)),
                        ",".join(sorted(remaining)),
                    )
                    stop_event.set()

            stream_task = asyncio.create_task(
                app.run_market_stream(cycle, stop_event, on_quote=on_quote)
            )
            loop = asyncio.get_running_loop()
            next_rest_poll = loop.time()
            try:
                while not self._stop.is_set():
                    if self._refresh.is_set():
                        LOG.info("position supervisor refresh requested by observation worker")
                        stop_event.set()
                        break
                    if stop_event.is_set():
                        break
                    if stream_task.done():
                        await stream_task
                        if stop_event.is_set():
                            break
                        raise RuntimeError("position WebSocket stream stopped unexpectedly")

                    market_stream = getattr(app, "market_stream", None)
                    if market_stream is not None:
                        expired_symbols = market_stream.expire_stale_quotes(
                            app.market_adapter.current_time_ms()
                        )
                        if expired_symbols:
                            LOG.error(
                                "position quotes expired without successful verification; "
                                "waiting for safe stream reconciliation symbols=%s",
                                ",".join(expired_symbols),
                            )
                    now = loop.time()
                    if now >= next_rest_poll:
                        current_symbols = tuple(sorted({
                            trade.symbol for trade in app.paper_engine(self.policy).open_trades
                        }))
                        if not current_symbols:
                            stop_event.set()
                            break
                        try:
                            # Blocking urllib I/O must not stall the asyncio WSS reader.
                            quote_count = await _poll_position_quotes(
                                app, current_symbols, on_quote
                            )
                            LOG.info(
                                "position REST quote fallback ok symbols=%s interval_seconds=5",
                                quote_count,
                            )
                        except Exception:
                            LOG.exception(
                                "position REST quote fallback failed; retaining open positions "
                                "and continuing WebSocket supervision"
                            )
                        next_rest_poll = loop.time() + POSITION_REST_POLL_SECONDS
                        if stop_event.is_set():
                            break

                    # Do not busy-loop; WSS continues independently between REST polls.
                    await asyncio.sleep(min(0.25, max(0.05, next_rest_poll - loop.time())))
            finally:
                stop_event.set()
                if not stream_task.done():
                    try:
                        await asyncio.wait_for(stream_task, timeout=12)
                    except asyncio.TimeoutError:
                        stream_task.cancel()
                        await asyncio.gather(stream_task, return_exceptions=True)

        asyncio.run(supervise())

    def _run(self) -> None:
        retry_delay = 1.0
        while not self._stop.is_set():
            with self._lock:
                # A cycle is not required to manage recovered positions:
                # run_market_stream derives subscriptions from the durable paper
                # book. This lets restart recovery begin before the first scan.
                cycle = self._cycle
            store = None
            try:
                # A dedicated connection prevents SQLite's thread-affinity
                # rules from being violated while the scanner owns its own
                # connection in the main thread.
                store = EvidenceStore(self.config.storage)
                if store.safe_hold:
                    raise RuntimeError("position supervisor evidence store is on safe hold")
                app = V6Application(self.config, store)
                engine = app.paper_engine(self.policy)
                if not engine.open_trades:
                    LOG.info("position supervisor ready; no open paper positions to monitor")
                    store.close()
                    store = None
                    # No open positions means no quote loop is needed. Sleep
                    # until the scanner announces a new entry or shutdown.
                    self._refresh.wait()
                    self._refresh.clear()
                    continue
                LOG.info(
                    "position supervisor starting; open_positions=%s symbols=%s",
                    len(engine.open_trades),
                    ",".join(sorted({trade.symbol for trade in engine.open_trades})),
                )
                self._run_stream(app, cycle)
                retry_delay = 1.0
            except Exception:
                if not self._stop.is_set():
                    LOG.exception(
                        "position stream supervisor failed; retrying after %.1fs",
                        retry_delay,
                    )
            finally:
                if store is not None:
                    store.close()
                self._refresh.clear()
            if not self._stop.is_set():
                self._stop.wait(retry_delay)
                retry_delay = min(retry_delay * 2, 30.0)

    def close(self) -> None:
        self._stop.set()
        self._refresh.set()
        self._thread.join(timeout=35)
        if self._thread.is_alive():
            LOG.error("position stream supervisor did not stop within 35 seconds")


def run_service(config_path: str, health_path: str, once: bool = False) -> int:
    config = load_config(config_path)
    logging.basicConfig(
        level=getattr(logging, config.operations.log_level),
        format="%(asctime)s %(levelname)s %(name)s %(message)s",
    )
    store = EvidenceStore(config.storage)
    if store.safe_hold:
        LOG.critical("evidence store integrity failed; refusing to start")
        store.close()
        return 2
    policy = _paper_policy(config)
    stopping = False

    def request_stop(signum, _frame):
        nonlocal stopping
        LOG.info("received signal %s; graceful shutdown requested", signum)
        stopping = True

    previous = {}
    for sig in (signal.SIGTERM, signal.SIGINT):
        previous[sig] = signal.signal(sig, request_stop)

    interval = config.scan.interval_seconds
    failures = 0
    cycle_number = 0
    acceptance = CycleAcceptanceTracker()
    health = HealthReporter(health_path, config.operations.health_interval_seconds)
    supervisor = _ContinuousStreamSupervisor(config, policy)
    # Start even in one-shot mode so shutdown always has a joinable worker;
    # no cycle is published in one-shot mode, so it never opens a stream.
    supervisor.start()
    app = None
    engine = None
    try:
        while not stopping:
            started = datetime.now(timezone.utc)
            started_monotonic = time.monotonic()
            try:
                health.set_stage("observation")
                # Rebuild the app-owned paper projection after each scan so
                # it sees closes committed by the independent WSS supervisor.
                app = V6Application(config, store)
                app.progress_callback = lambda completed, total: health.update({
                    "candle_fetch_progress": {"completed": completed, "total": total}
                })
                cycle = app.run_observation_cycle()
                engine = app.paper_engine(policy)
                exchange_time_ms = cycle.snapshot.exchange_time_ms
                if exchange_time_ms is None:
                    exchange_time_ms = int(started.timestamp() * 1000)
                wait_seconds = seconds_until_next_boundary(
                    exchange_time_ms, interval, time.monotonic() - started_monotonic
                )
                disk_percent = disk_usage_percent(config.storage.sqlite_path)
                disk_critical = disk_percent >= 85.0
                if disk_percent >= 70.0:
                    LOG.warning(
                        "evidence filesystem usage is elevated: %.1f%%; "
                        "historical evidence will not be deleted automatically",
                        disk_percent,
                    )
                if disk_critical:
                    LOG.error(
                        "evidence filesystem usage reached %.1f%%; "
                        "new paper entries are disabled until space is recovered",
                        disk_percent,
                    )
                opened_new_position = False
                if not once:
                    # Candidate entry checks run once per completed scan using
                    # fresh REST quotes. WSS never creates new positions.
                    for decision in (() if disk_critical else cycle.decisions.shortlist):
                        # Capacity is an execution constraint, not a strategy rejection.
                        # Persist it separately and avoid unnecessary quote requests.
                        if len(engine.open_trades) >= config.paper.max_concurrent_positions:
                            app.record_paper_entry_skip(
                                cycle, decision.decision_id, "MAX_CONCURRENT_POSITIONS",
                                open_position_count=len(engine.open_trades),
                            )
                            LOG.info(
                                "paper entry skipped symbol=%s reason=MAX_CONCURRENT_POSITIONS "
                                "open_positions=%s capacity=%s",
                                decision.symbol, len(engine.open_trades),
                                config.paper.max_concurrent_positions,
                            )
                            continue
                        try:
                            trade = app.open_selected_paper_trade(
                                cycle, decision.decision_id, None, policy
                            )
                            opened_new_position = True
                            LOG.info(
                                "paper entry opened symbol=%s side=%s quantity=%s equity=%s",
                                trade.symbol, trade.side.value, trade.quantity, engine.equity,
                            )
                        except PaperTradeRejected as exc:
                            app.record_paper_entry_skip(
                                cycle, decision.decision_id, exc.reason_code,
                                open_position_count=len(engine.open_trades),
                            )
                            LOG.info("paper entry skipped symbol=%s reason=%s", decision.symbol, exc.reason_code)
                        except Exception:
                            engine.enter_safe_hold()
                            LOG.exception("unexpected paper entry failure; account placed on safe hold")
                            break
                    engine = app.paper_engine(policy)
                    # The supervisor continues monitoring existing positions
                    # during the scan. Restart only when the position set may
                    # have changed, so its WSS subscriptions remain exact.
                    supervisor.update_cycle(cycle, refresh_subscriptions=opened_new_position)
                    health.set_stage(
                        "stream_supervision" if engine.open_trades else "idle_wait"
                    )

                # Measure scan and entry work, excluding the scheduled wait.
                scan_duration = time.monotonic() - started_monotonic
                failures = 0
                cycle_number += 1
                acceptance_snapshot = acceptance.record_success(scan_duration)
                health.update({
                    "cycle_number": cycle_number,
                    "last_scan_completed_at": datetime.now(timezone.utc).isoformat(),
                    "last_scan_duration_seconds": round(scan_duration, 3),
                    **acceptance_snapshot,
                })
                if not once:
                    _wait_without_stream(wait_seconds, lambda: stopping)
                    # Refresh health from the ledger after concurrent WSS closes.
                    engine = V6Application(config, store).paper_engine(policy)
                disk_percent = disk_usage_percent(config.storage.sqlite_path)
                payload = {
                    "status": "ok",
                    "stage": "cycle_complete",
                    "stage_started_at": datetime.now(timezone.utc).isoformat(),
                    "last_cycle_completed_at": datetime.now(timezone.utc).isoformat(),
                    "cycle_number": cycle_number,
                    "scan_id": cycle.decisions.scan_id,
                    "eligible_symbols": len(cycle.snapshot.eligible_symbols),
                    "decisions": len(cycle.decisions.decisions),
                    "shortlist": len(cycle.decisions.shortlist),
                    "paper_equity_usdt": str(engine.equity),
                    "disk_usage_percent": round(disk_percent, 2),
                    "disk_critical": disk_percent >= 85.0,
                    "paper_open_positions": len(engine.open_trades),
                    "paper_reset_count": engine.reset_count,
                    "paper_reset_pending": engine.reset_pending,
                    "paper_safe_hold": engine.safe_hold,
                    "evidence_safe_hold": store.safe_hold,
                }
                health.update(payload)
                LOG.info(
                    "cycle=%s scan_id=%s eligible=%s decisions=%s shortlist=%s "
                    "paper_equity=%s open_positions=%s resets=%s",
                    cycle_number, cycle.decisions.scan_id,
                    len(cycle.snapshot.eligible_symbols),
                    len(cycle.decisions.decisions),
                    len(cycle.decisions.shortlist),
                    engine.equity, len(engine.open_trades), engine.reset_count,
                )
            except Exception:
                failures += 1
                acceptance_snapshot = acceptance.record_failure()
                health.update(acceptance_snapshot)
                LOG.exception("observation/paper cycle failed (%s consecutive)", failures)
                if app is not None:
                    try:
                        engine = app.paper_engine(policy)
                    except Exception:
                        engine = None
                health.update({
                    "status": "error",
                    "stage": "error",
                    "stage_started_at": datetime.now(timezone.utc).isoformat(),
                    "consecutive_failures": failures,
                    "paper_equity_usdt": str(engine.equity) if engine is not None else None,
                    "paper_open_positions": len(engine.open_trades) if engine is not None else None,
                    "paper_safe_hold": engine.safe_hold if engine is not None else None,
                })
                if failures >= 5:
                    LOG.critical("five consecutive cycle failures; exiting for service-manager restart")
                    return 1
            if once:
                return 0 if failures == 0 else 1
            if (datetime.now(timezone.utc) - started).total_seconds() > interval * 2:
                LOG.warning("observation and paper supervision cycle exceeded twice the configured interval")
    finally:
        supervisor.close()
        health.close()
        store.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        LOG.info("service stopped; evidence store closed")
    return 0
