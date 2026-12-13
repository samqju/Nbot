"""Operational lifecycle for the V6 public-data observation service.

This service deliberately captures and persists observations only. It does not
open paper positions automatically and has no live-order capability.
"""
from __future__ import annotations

import json
import logging
import os
import signal
import sqlite3
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .app import V6Application
from .config import AppConfig
from .evidence import EvidenceStore

LOG = logging.getLogger("nbot.runtime")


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
        return True, f"healthy; heartbeat age {age:.0f}s"
    except (OSError, ValueError, KeyError, TypeError) as exc:
        return False, f"health record unavailable or invalid: {exc}"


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
    """Create a consistent SQLite backup using SQLite's online backup API."""
    src = sqlite3.connect(f"file:{Path(source).expanduser()}?mode=ro", uri=True, timeout=10)
    dst_path = Path(destination).expanduser()
    dst_path.parent.mkdir(parents=True, exist_ok=True)
    dst = sqlite3.connect(dst_path)
    try:
        src.backup(dst)
        result = dst.execute("PRAGMA integrity_check").fetchone()[0]
        if result != "ok":
            raise RuntimeError(f"backup integrity check failed: {result}")
    finally:
        dst.close()
        src.close()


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
    app = V6Application(config, store)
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
    next_run = time.monotonic()
    cycle_number = 0
    try:
        while not stopping:
            delay = next_run - time.monotonic()
            if delay > 0:
                # Short sleeps keep signal-driven shutdown responsive.
                time.sleep(min(delay, 1.0))
                continue
            started = datetime.now(timezone.utc)
            try:
                cycle = app.run_observation_cycle()
                failures = 0
                cycle_number += 1
                payload = {
                    "status": "ok",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "cycle_number": cycle_number,
                    "scan_id": cycle.decisions.scan_id,
                    "eligible_symbols": len(cycle.snapshot.eligible_symbols),
                    "decisions": len(cycle.decisions.decisions),
                    "shortlist": len(cycle.decisions.shortlist),
                    "evidence_safe_hold": store.safe_hold,
                }
                write_health(health_path, payload)
                LOG.info(
                    "cycle=%s scan_id=%s eligible=%s decisions=%s shortlist=%s",
                    cycle_number, cycle.decisions.scan_id,
                    len(cycle.snapshot.eligible_symbols),
                    len(cycle.decisions.decisions),
                    len(cycle.decisions.shortlist),
                )
            except Exception:
                failures += 1
                LOG.exception("observation cycle failed (%s consecutive)", failures)
                write_health(health_path, {
                    "status": "error",
                    "updated_at": datetime.now(timezone.utc).isoformat(),
                    "consecutive_failures": failures,
                })
                if failures >= 5:
                    LOG.critical("five consecutive cycle failures; exiting for service-manager restart")
                    return 1
            if once:
                return 0 if failures == 0 else 1
            next_run = max(next_run + interval, time.monotonic())
            if (datetime.now(timezone.utc) - started).total_seconds() > interval:
                LOG.warning("observation cycle exceeded configured interval")
    finally:
        store.close()
        for sig, handler in previous.items():
            signal.signal(sig, handler)
        LOG.info("service stopped; evidence store closed")
    return 0
