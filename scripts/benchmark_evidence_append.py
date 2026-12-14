"""Synthetic append-throughput benchmark for the evidence ledger.

Run with: python scripts/benchmark_evidence_append.py
Uses a temporary database and never touches a user's live evidence.
"""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
import tempfile
from time import perf_counter

from nbot.config import StorageConfig
from nbot.domain import RecordEnvelope
from nbot.evidence import EvidenceStore


def main() -> None:
    with tempfile.TemporaryDirectory(prefix="nbot-evidence-bench-") as directory:
        database = Path(directory) / "benchmark.sqlite3"
        started = perf_counter()
        with EvidenceStore(StorageConfig(sqlite_path=str(database))) as store:
            previous = 0
            for target in (1_000, 5_000, 10_000):
                batch_started = perf_counter()
                for index in range(previous, target):
                    record = RecordEnvelope(
                        record_id=f"benchmark-{index}",
                        record_type="benchmark.append",
                        schema_version=1,
                        occurred_at=datetime(2026, 12, 14, tzinfo=timezone.utc),
                        payload={"index": index, "symbol": "BTCUSDT"},
                        config_digest="b" * 64,
                    )
                    store.append(record)
                elapsed = perf_counter() - batch_started
                count = target - previous
                print(
                    f"records={target} batch={count} elapsed_seconds={elapsed:.3f} "
                    f"append_per_second={count / elapsed:.1f}"
                )
                previous = target
            audit_started = perf_counter()
            report = store.verify_integrity()
            audit_elapsed = perf_counter() - audit_started
            if not report.ok or report.records_checked != 10_000:
                raise SystemExit(f"final integrity audit failed: {report}")
            print(
                f"integrity_audit=passed records_checked={report.records_checked} "
                f"elapsed_seconds={audit_elapsed:.3f}"
            )
        print(f"total_seconds={perf_counter() - started:.3f}")


if __name__ == "__main__":
    main()
